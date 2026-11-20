"""D的接口：联网搜索、数据获取和Git操作。"""

import json
import os
import re
import ipaddress
import socket
import urllib.parse
import urllib.request
from typing import Protocol

from contracts import ToolRequest, ToolResult, ToolSpec
from local_tools.workspace import WorkspaceAccess


class ExternalTools(Protocol):
    def list_tools(self) -> tuple[ToolSpec, ...]:
        """将external_specs返回给workflow/engine.py:Workflow.run_until_blocked(...)。
        覆盖搜索、数据获取、Git提交和GitHub推送，并标明哪些工具需要授权。
        """
        ...

    def execute(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)发送的request、workspace。
        将artifact_id发送到local_tools/workspace.py:WorkspaceAccess.read_artifact(...)，接收content。
        将relative_path、content发送到local_tools/workspace.py:WorkspaceAccess.write_file(...)，接收artifact。
        将argv、timeout_seconds发送到local_tools/workspace.py:WorkspaceAccess.run_command(...)，接收command_result。
        根据工具类型选择上述调用，将状态、来源、提交编号、远端确认、产物或错误写入result，
        连同原task_id、action_id返回给workflow/engine.py:Workflow.run_until_blocked(...)。
        """
        ...


# ---------------------------------------------------------------------------
# D 的真实实现。
#
# 资源通道约束：execute 内只使用 workspace 的三个通道（read_artifact /
# write_file / run_command），不直接 open()/subprocess；联网搜索与下载是
# D 的本职，由本模块直接发起 HTTP 请求。
#
# D→C 沙箱命令契约（C 实现 WorkspaceAccess.run_command 时需支持）：
#   ("git", "add", "-A") 或 ("git", "add", "--", <沙箱内相对路径>)
#   ("git", "commit", "-m", <message>)
#   ("git", "rev-parse", "HEAD")
#   ("git", "push", <target>, <commit_id>)
# 约定：命令的工作目录是该 Agent 沙箱根目录，且沙箱根已 git init 并预配
# user.name / user.email（由 C/A 负责初始化）。
#
# 密钥安全：DEEPSEEK_API_KEY 只从环境变量读取，仅用于 Authorization 头，
# 绝不打印、写日志或拼进错误消息。
# ---------------------------------------------------------------------------

DEEPSEEK_API_BASE = "https://api.deepseek.com"
SEARCH_COUNT = 8
SEARCH_TIMEOUT_SECONDS = 15.0
FETCH_TIMEOUT_SECONDS = 30.0
DOWNLOAD_TIMEOUT_SECONDS = 20.0
DOWNLOAD_MAX_BYTES = 10 * 1024 * 1024
USER_AGENT = "NLP-Final-Project-ExternalTools/1.0"
WIKIPEDIA_HOSTS = ("zh.wikipedia.org", "en.wikipedia.org")


def _tool(
    name: str, description: str, *required: str,
    optional: tuple[str, ...] = (), approval: bool = False,
) -> ToolSpec:
    properties = {key: {"type": "string"} for key in (*required, *optional)}
    return ToolSpec(
        name, description, {"properties": properties, "required": list(required)}, approval,
    )


def _succeeded(request: ToolRequest, *artifacts, **data) -> ToolResult:
    return ToolResult(request.task_id, request.action_id, "succeeded", data, artifacts)


def _failed(request: ToolRequest, reason: str, **data) -> ToolResult:
    return ToolResult(request.task_id, request.action_id, "failed", data, error=reason)


def _api_key() -> str:
    # 只取用，不打印：key 仅进入 Authorization 头。
    return os.environ.get("DEEPSEEK_API_KEY", "")


def _post_json(path: str, payload: dict, timeout_seconds: float) -> dict:
    key = _api_key()
    if not key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY。")
    request = urllib.request.Request(
        f"{DEEPSEEK_API_BASE}{path}",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _search_deepseek(query: str, count: int) -> list[dict]:
    payload = _post_json(
        "/v1/tools/search", {"query": query[:128], "count": count}, SEARCH_TIMEOUT_SECONDS,
    )
    rows = []
    for row in payload.get("results") or []:
        url = str(row.get("url") or "")
        if url:
            rows.append({
                "title": str(row.get("title") or ""),
                "url": url,
                "snippet": str(row.get("snippet") or row.get("summary") or ""),
            })
    return rows


def _search_ddgs(query: str, count: int) -> list[dict]:
    from ddgs import DDGS  # 延迟导入：缺包时回退下一来源

    rows = DDGS().text(query, max_results=count)
    results = []
    for row in rows or []:
        url = str(row.get("href") or row.get("url") or "")
        if url:
            results.append({
                "title": str(row.get("title") or ""),
                "url": url,
                "snippet": str(row.get("body") or row.get("snippet") or ""),
            })
    return results


def _search_wikipedia(query: str, count: int) -> list[dict]:
    for host in WIKIPEDIA_HOSTS:
        params = urllib.parse.urlencode({
            "action": "query", "list": "search", "srsearch": query,
            "srlimit": str(count), "format": "json",
        })
        request = urllib.request.Request(
            f"https://{host}/w/api.php?{params}", headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=SEARCH_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rows = []
        for row in (payload.get("query") or {}).get("search") or []:
            title = str(row.get("title") or "")
            if title:
                rows.append({
                    "title": title,
                    "url": f"https://{host}/wiki/{urllib.parse.quote(title.replace(' ', '_'))}",
                    "snippet": re.sub(r"<[^>]+>", "", str(row.get("snippet") or "")),
                })
        if rows:
            return rows
    return []


SEARCH_PROVIDERS = (
    ("ddgs", _search_ddgs),
    ("wikipedia", _search_wikipedia),
)


def _filename_from_url(url: str) -> str:
    path = urllib.parse.urlsplit(url).path
    return urllib.parse.unquote(path.rsplit("/", 1)[-1])


def _normalize_name(name: str, ext: str) -> str:
    # 产物只允许 .md/.txt：名字已带该后缀则保留，否则剥掉原后缀补默认后缀。
    name = name.strip()
    if name.lower().endswith((".md", ".txt")):
        stem = name
    else:
        stem = os.path.splitext(name)[0] + ext
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._")
    return clean or "download" + ext


def _http_get(url: str) -> bytes:
    _public_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.build_opener(_PublicRedirect()).open(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
        content = response.read(DOWNLOAD_MAX_BYTES + 1)
    if len(content) > DOWNLOAD_MAX_BYTES:
        raise ValueError("下载内容超过大小上限。")
    return content


def _public_url(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or (parsed.port is not None and parsed.port not in {80, 443})):
        raise ValueError("下载只允许公开HTTP/HTTPS地址，不允许本地文件或凭据。")
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
                                  type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("不允许访问本机、内网或保留地址。")


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_direct(url):
    # 标准公开网页请求；不将搜索或下载请求发到未经确认的模型API路径。
    content = _http_get(url).decode("utf-8")
    if "<html" in content[:1024].lower() or "<!doctype html" in content[:1024].lower():
        from html import unescape
        content = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", content)
        content = unescape(re.sub(r"(?s)<[^>]+>", "\n", content))
    return "", content


def _fetch_deepseek(url: str) -> tuple[str, str]:
    payload = _post_json("/v1/tools/fetch", {"url": url[:8192]}, FETCH_TIMEOUT_SECONDS)
    return str(payload.get("title") or ""), str(payload.get("content") or "")


class RealExternalTools:
    """真实外部工具：DeepSeek Search/Fetch 优先，ddgs、Wikipedia 与直连 GET 兜底，Git 走 run_command。"""

    GIT_TIMEOUTS = {"add": 10.0, "commit": 30.0, "rev_parse": 10.0, "push": 60.0}

    def __init__(self, search_providers=None, fetcher=None, http_get=None):
        # 注入点仅供自检替换，默认即上面的模块级真实来源。
        self._search_providers = (
            tuple(search_providers) if search_providers is not None else SEARCH_PROVIDERS
        )
        self._fetcher = fetcher if fetcher is not None else _fetch_direct
        self._http_get = http_get if http_get is not None else _http_get

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return (
            _tool("search", "真实联网搜索并返回来源：ddgs、Wikipedia依次回退", "query"),
            _tool(
                "download", "下载公开网页文字写入工作空间，保留来源；失败时可使用backup_url",
                "source", optional=("filename", "backup_url"),
            ),
            _tool(
                "git_commit", "校验产物可读后在沙箱内git提交，返回提交编号",
                "artifact_id", "message", optional=("path",),
            ),
            _tool("git_push", "把提交推送到远端目标，需要用户授权", "target", "commit_id", approval=True),
        )

    def execute(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        handlers = {
            "search": self._run_search,
            "download": self._run_download,
            "git_commit": self._run_git_commit,
            "git_push": self._run_git_push,
        }
        handler = handlers.get(request.tool_name)
        if handler is None:
            return _failed(request, "未知外部工具。")
        return handler(request, workspace)

    def _run_search(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        query = str(request.arguments.get("query") or "").strip()
        if not query:
            return _failed(request, "搜索词不能为空。")
        attempts = []
        for name, provider in self._search_providers:
            try:
                rows = provider(query, SEARCH_COUNT)
            except Exception as error:  # 网络、密钥或依赖失败时继续下一来源
                attempts.append({"provider": name, "error": str(error)})
                continue
            if rows:
                urls = [row["url"] for row in rows]
                return _succeeded(
                    request, provider=name, primary=urls[0],
                    backup=urls[1] if len(urls) > 1 else urls[0],
                    results=rows[:5], attempts=attempts,
                )
            attempts.append({"provider": name, "error": "无结果"})
        detail = "；".join(f"{row['provider']}: {row['error']}" for row in attempts)
        return _failed(request, detail or "所有搜索来源均不可用。", attempts=attempts)

    def _run_download(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        sources = [("primary", str(request.arguments.get("source") or "").strip())]
        if request.arguments.get("backup_url"):
            sources.append(("backup", str(request.arguments["backup_url"]).strip()))
        attempts = []
        for label, url in sources:
            if not url:
                continue
            name = str(request.arguments.get("filename") or "") or _filename_from_url(url)
            try:
                title, markdown = self._fetcher(url)
                if markdown.strip():
                    content = markdown.encode("utf-8")
                    ref = workspace.write_file(_normalize_name(name, ".md"), content)
                    return _succeeded(
                        request, ref, via="web_text", source=url, title=title,
                        bytes=len(content), attempts=attempts,
                    )
                attempts.append({"via": "web_text", "url": url, "error": "无可用内容"})
            except Exception as error:  # Fetch 失败转直连兜底
                attempts.append({"via": "web_text", "url": url, "error": str(error)})
            try:
                content = self._http_get(url)
                ref = workspace.write_file(_normalize_name(name, ".txt"), content)
                return _succeeded(
                    request, ref, via="direct_get", source=url, bytes=len(content),
                    attempts=attempts,
                )
            except Exception as error:
                attempts.append({"via": "direct_get", "url": url, "error": str(error)})
        detail = "；".join(f"{row['via']} {row['url']}: {row['error']}" for row in attempts)
        return _failed(request, detail or "缺少下载来源。", attempts=attempts)

    def _run_git_commit(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        artifact_id = str(request.arguments.get("artifact_id") or "")
        message = str(request.arguments.get("message") or "").strip()
        if not artifact_id:
            return _failed(request, "缺少产物编号。")
        if not message:
            return _failed(request, "提交信息不能为空。")
        try:
            # 权限与存在性校验，时序对齐 demo：先读产物，再提交。
            workspace.read_artifact(artifact_id)
        except (KeyError, OSError, PermissionError, ValueError) as error:
            return _failed(request, f"产物不可读：{error}")
        path = str(request.arguments.get("path") or "").strip()
        add_argv = ("git", "add", "--", path) if path else ("git", "add", "-A")
        steps = (
            (add_argv, self.GIT_TIMEOUTS["add"]),
            (("git", "commit", "-m", message), self.GIT_TIMEOUTS["commit"]),
            (("git", "rev-parse", "HEAD"), self.GIT_TIMEOUTS["rev_parse"]),
        )
        for argv, timeout_seconds in steps:
            command_result = workspace.run_command(argv, timeout_seconds)
            if command_result.timed_out:
                return _failed(request, f"命令超时：{' '.join(argv)}")
            if command_result.exit_code != 0:
                return _failed(
                    request,
                    command_result.stderr or command_result.stdout or f"命令失败：{' '.join(argv)}",
                )
        # 最后一步是 rev-parse，其 stdout 即提交编号。
        return _succeeded(request, commit_id=command_result.stdout.strip())

    def _run_git_push(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        target = str(request.arguments.get("target") or "").strip()
        commit_id = str(request.arguments.get("commit_id") or "").strip()
        if not target or not commit_id:
            return _failed(request, "缺少推送目标或提交编号。")
        command_result = workspace.run_command(
            ("git", "push", target, commit_id), self.GIT_TIMEOUTS["push"],
        )
        if command_result.timed_out:
            return _failed(request, "命令超时：git push")
        if command_result.exit_code != 0:
            return _failed(
                request,
                command_result.stderr or command_result.stdout or "git push 失败。",
            )
        return _succeeded(
            request, remote=target, commit_id=commit_id, confirmed=True,
            output=command_result.stdout.strip(),
        )

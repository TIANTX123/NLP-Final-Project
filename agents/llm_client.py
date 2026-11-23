"""LLM 客户端抽象：DeepSeek（OpenAI 兼容）与 FakeLLM（单测）。"""

from __future__ import annotations

import json
import http.client
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

_ENV_LOADED = False


def load_local_env(*, force: bool = False) -> Path | None:
    """从 agents/.env 或项目根 .env 加载密钥到 os.environ（不覆盖已有环境变量）。

    本地一次性配置：复制 agents/.env.example 为 agents/.env，填入 DEEPSEEK_API_KEY；搜索可选 SERPAPI_API_KEY。
    两个文件都存在时按 agents/.env 优先，根 .env 补充缺项；shell 环境变量最高优先。
    agents/.env 已在 .gitignore 中，勿提交。
    """
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return None

    here = Path(__file__).resolve().parent
    candidates = (here / ".env", here.parent / ".env")
    loaded_from: Path | None = None
    for path in candidates:
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            if key not in {"DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL", "SERPAPI_API_KEY"} or not value:
                continue
            # 已在 shell 里设置的优先，不覆盖
            if os.environ.get(key, "").strip():
                continue
            os.environ[key] = value
        if loaded_from is None:
            loaded_from = path
        # Continue so the project-root file can supply a missing search key.

    _ENV_LOADED = True
    return loaded_from


class LLMError(RuntimeError):
    """调用或配置 LLM 失败。"""


class LLMClient(Protocol):
    def chat(self, messages: list[dict[str, str]]) -> str:
        """返回模型文本（期望为 JSON 动作）。"""
        ...


@dataclass
class FakeLLM:
    """按预设响应队列返回；单测无 key 时使用。"""

    responses: list[str] = field(default_factory=list)
    calls: list[list[dict[str, str]]] = field(default_factory=list)

    def chat(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        if not self.responses:
            raise LLMError("FakeLLM 没有更多预设响应")
        return self.responses.pop(0)


@dataclass
class DeepSeekClient:
    """DeepSeek Chat Completions（OpenAI 兼容 HTTP）。"""

    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    timeout_seconds: float = 60.0

    @classmethod
    def from_env(cls) -> "DeepSeekClient":
        load_local_env()
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not api_key:
            raise LLMError(
                "未设置 DEEPSEEK_API_KEY。请复制 agents/.env.example 为 agents/.env "
                "并填入密钥，或设置环境变量后再使用真实 LLM；测试可注入 FakeLLM。"
            )
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
        model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        return cls(api_key=api_key, base_url=base_url, model=model)

    def chat(self, messages: list[dict[str, str]]) -> str:
        url = f"{self.base_url}/v1/chat/completions"
        body = json.dumps(
            {
                "model": self.model,
                "messages": messages,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").replace(self.api_key, "[REDACTED]")
            raise LLMError(f"DeepSeek HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"DeepSeek 网络错误: {exc}") from exc
        except (TimeoutError, ConnectionError) as exc:
            # socket读取超时不一定包装为URLError，统一交给B的有限重试。
            raise LLMError("DeepSeek请求超时或连接中断，请重试。") from exc
        except http.client.HTTPException as exc:
            # 半截响应不可解析成动作；统一交给AgentService有限重试整个请求。
            raise LLMError("DeepSeek响应接收中断，未获得完整结果，请重试。") from exc
        except json.JSONDecodeError as exc:
            raise LLMError(f"DeepSeek 响应不是合法 JSON: {exc}") from exc

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"DeepSeek 响应缺少 choices.message.content: {payload}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMError("DeepSeek 返回空 content")
        return content

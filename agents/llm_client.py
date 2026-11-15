"""LLM 客户端抽象：DeepSeek（OpenAI 兼容）与 FakeLLM（单测）。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol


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
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not api_key:
            raise LLMError(
                "未设置 DEEPSEEK_API_KEY。请配置环境变量后再使用真实 LLM，"
                "或在测试中注入 FakeLLM。"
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
            detail = exc.read().decode("utf-8", errors="replace")
            raise LLMError(f"DeepSeek HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"DeepSeek 网络错误: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise LLMError(f"DeepSeek 响应不是合法 JSON: {exc}") from exc

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"DeepSeek 响应缺少 choices.message.content: {payload}") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMError("DeepSeek 返回空 content")
        return content

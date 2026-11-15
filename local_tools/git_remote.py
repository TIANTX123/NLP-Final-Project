"""Immutable deployment policy; never construct this from model tool arguments."""

from dataclasses import dataclass, field
from hashlib import sha256
import re
from typing import Callable
from urllib.parse import urlsplit


@dataclass(frozen=True)
class GitCredentials:
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __post_init__(self):
        if (not isinstance(self.username, str)
                or not re.fullmatch(r"[A-Za-z0-9._@+-]{1,128}", self.username)
                or not isinstance(self.password, str) or not 1 <= len(self.password) <= 8192
                or any(ord(c) < 32 or ord(c) == 127 for c in self.password)):
            raise ValueError("无效的 Git 凭据格式。")


@dataclass(frozen=True)
class GitRemote:
    url: str
    branch_prefix: str = "nlp-artifacts"
    credential_provider: Callable[[str], GitCredentials] | None = field(default=None, repr=False, compare=False)
    network: str = "bridge"
    ca_certificate: str | None = field(default=None, repr=False)

    def __post_init__(self):
        try:
            parsed = urlsplit(self.url)
            port = parsed.port
            if (not isinstance(self.url, str) or len(self.url) > 1024 or parsed.scheme != "https"
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment or not parsed.hostname
                    or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", parsed.hostname)
                    or (port is not None and not 1 <= port <= 65535)
                    or not re.fullmatch(r"/(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.git", parsed.path)
                    or any(p in {".", ".."} for p in parsed.path.split("/"))):
                raise ValueError()
            canonical = "https://" + parsed.hostname + (f":{port}" if port not in (None, 443) else "") + parsed.path
            if self.url != canonical:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise ValueError("Git 远端必须是规范 HTTPS 仓库地址，不含凭据、查询或片段。") from None
        if not isinstance(self.branch_prefix, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_-]{0,63}){0,2}", self.branch_prefix):
            raise ValueError("Git 分支前缀不符合限制。")
        if (not isinstance(self.network, str) or self.network in {"host", "none"}
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", self.network)):
            raise ValueError("Git 联网容器必须使用 bridge 或可信命名网络。")
        if self.credential_provider is not None and not callable(self.credential_provider):
            raise ValueError("Git 凭据必须由可信可调用提供器提供。")
        if self.ca_certificate is not None and (not isinstance(self.ca_certificate, str)
                or len(self.ca_certificate) > 65536
                or not self.ca_certificate.startswith("-----BEGIN CERTIFICATE-----\n")
                or not self.ca_certificate.rstrip().endswith("-----END CERTIFICATE-----")):
            raise ValueError("自定义 CA 必须为大小受限的 PEM 证书。")

    def target_for(self, agent_id: str, task_key: str) -> dict:
        if not isinstance(agent_id, str) or not agent_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", task_key):
            raise ValueError("无效的 Agent 或任务标识。")
        return {"remote_url": self.url,
                "ref": f"refs/heads/{self.branch_prefix}/{sha256(agent_id.encode()).hexdigest()}/{task_key}",
                "network": self.network,
                "ca_sha256": sha256((self.ca_certificate or "").encode()).hexdigest()}

    def worker_config(self) -> dict:
        credentials = None
        if self.credential_provider is not None:
            try:
                supplied = self.credential_provider(self.url)
                if not isinstance(supplied, GitCredentials):
                    raise ValueError()
                credentials = {"username": supplied.username, "password": supplied.password}
            except Exception:
                raise OSError("Git 凭据提供器未能提供有效凭据。") from None
        return {"url": self.url, "ca_certificate": self.ca_certificate, "credentials": credentials}

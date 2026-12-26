"""Phase 3 / 3.1：3.2 路由的鉴权策略**预留**（纯配置 / 域模型，本轮不挂任何 HTTP 路由）。

策略（与 3.2 ``/api/v1/headless/*`` 直接挂载）：

* 未配置 ``ANYLO_API_TOKENS``：仅放行本机回环（``127.0.0.1`` / ``::1``，含 IPv4 映射与
  ``localhost``），非本机访问一律拒绝；
* 已配置 ``ANYLO_API_TOKENS``（逗号分隔的 token 列表）：无论来源都必须携带
  ``Authorization: Bearer <token>`` 且 token 命中白名单。

本模块不做任何网络监听或路由注册，只提供判定函数，供 3.2 依赖注入。
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass

#: token 白名单环境变量名
ANYLO_API_TOKENS_ENV = "ANYLO_API_TOKENS"

#: 视为本机回环的客户端地址
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"})


@dataclass(frozen=True)
class AuthDecision:
    """一次鉴权判定结果。"""

    allowed: bool
    reason: str
    scheme: str

    def __bool__(self) -> bool:  # pragma: no cover - 便捷用法
        return self.allowed


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """从 ``Authorization`` 头解析 Bearer token（大小写不敏感的 scheme）。"""
    if not authorization_header:
        return None
    parts = str(authorization_header).strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


@dataclass(frozen=True)
class ApiTokenPolicy:
    """``ANYLO_API_TOKENS`` 鉴权策略。"""

    tokens: frozenset[str] = frozenset()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ApiTokenPolicy:
        """从环境变量构造（逗号分隔，去空白与空项）。"""
        source = env if env is not None else os.environ
        raw = str(source.get(ANYLO_API_TOKENS_ENV) or "")
        tokens = frozenset(item.strip() for item in raw.split(",") if item.strip())
        return cls(tokens=tokens)

    @property
    def configured(self) -> bool:
        return bool(self.tokens)

    def requires_token(self, client_host: str | None) -> bool:
        """是否必须携带 Bearer Token：已配置 token 或非本机回环访问时为 ``True``。"""
        if self.configured:
            return True
        return not self.is_loopback(client_host)

    @staticmethod
    def is_loopback(client_host: str | None) -> bool:
        return str(client_host or "").strip().lower() in LOOPBACK_HOSTS

    def authorize(
        self, *, client_host: str | None, authorization_header: str | None = None
    ) -> AuthDecision:
        """判定一次请求是否放行。"""
        if not self.requires_token(client_host):
            return AuthDecision(True, "loopback_no_token", "none")

        if not self.configured:
            return AuthDecision(False, "token_required_non_loopback", "bearer")

        token = extract_bearer_token(authorization_header)
        if token is None:
            return AuthDecision(False, "missing_bearer_token", "bearer")
        for candidate in self.tokens:
            if hmac.compare_digest(candidate, token):
                return AuthDecision(True, "token_matched", "bearer")
        return AuthDecision(False, "token_not_in_allowlist", "bearer")

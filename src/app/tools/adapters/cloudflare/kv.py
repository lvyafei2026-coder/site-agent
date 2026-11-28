# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""Agent 私有运行标记的 KV 适配器。

热词、候选、人工状态、SERP / Trends 和分析正文全部存入 radar-db。
这里仅保留 agent: 前缀下的短期运行标记；不提供共享业务表或整表读改写。
"""

from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

import requests


class WorkersKV:
    PREFIX = "agent:"

    def __init__(self, account_id: str, namespace_id: str, api_token: str):
        self.account_id = account_id
        self.namespace_id = namespace_id
        self.api_token = api_token

    @classmethod
    def from_env(cls) -> "WorkersKV":
        return cls(
            account_id=os.environ.get("CF_ACCOUNT_ID", ""),
            namespace_id=os.environ.get("KV_NAMESPACE_ID", ""),
            api_token=os.environ.get("CF_API_TOKEN", ""),
        )

    @property
    def configured(self) -> bool:
        return bool(self.account_id and self.namespace_id and self.api_token)

    def _request(self, method: str, key: str, *, body: str | None = None,
                 ttl_sec: int | None = None) -> tuple[int, str]:
        if not self.configured:
            raise RuntimeError("Agent KV credentials are not configured")
        name = key if key.startswith(self.PREFIX) else self.PREFIX + key
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}"
            f"/storage/kv/namespaces/{self.namespace_id}/values/"
            f"{urllib.parse.quote(name, safe='')}"
        )
        params = {"expiration_ttl": max(60, int(ttl_sec))} if ttl_sec else None
        headers = {"Authorization": "Bearer " + self.api_token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = requests.request(
                method, url, params=params, headers=headers, data=body, timeout=30
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Agent KV request failed: {exc}") from exc
        return response.status_code, response.text

    def get(self, key: str, default: Any = None) -> Any:
        status, text = self._request("GET", key)
        if status == 404:
            return default
        if status != 200:
            raise RuntimeError(f"Agent KV read failed: HTTP {status} {text[:120]}")
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return text

    def put(self, key: str, value: Any, ttl_sec: int | None = None) -> None:
        try:
            body = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Agent KV value is not JSON serializable: {exc}") from exc
        status, text = self._request("PUT", key, body=body, ttl_sec=ttl_sec)
        if status not in (200, 201):
            raise RuntimeError(f"Agent KV write failed: HTTP {status} {text[:120]}")

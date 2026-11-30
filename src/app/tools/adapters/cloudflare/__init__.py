# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""Cloudflare 适配器：业务 D1、埋点 D1 与 Agent 运行标记 KV。"""

from .client import CloudflareClient
from .database import D1Database
from .kv import WorkersKV
from src.app.config import CLICKS_DB_ID

_business_client = CloudflareClient()
_analytics_client = CloudflareClient(database_id=CLICKS_DB_ID)

database = D1Database(_business_client)
radar_database = database
analytics_database = D1Database(_analytics_client)
keyvalue = WorkersKV.from_env()

__all__ = [
    "CloudflareClient", "D1Database", "WorkersKV",
    "database", "radar_database", "analytics_database", "keyvalue",
]

# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""Cloudflare 适配器：Agent 台账 D1、Radar 业务 D1 与 Agent 运行标记 KV。"""

from src.app.config import RADAR_DB_ID

from .client import CloudflareClient
from .database import D1Database
from .kv import WorkersKV

_client = CloudflareClient()
database = D1Database(_client)
radar_database = D1Database(CloudflareClient(database_id=RADAR_DB_ID))
keyvalue = WorkersKV.from_env()

__all__ = [
    "CloudflareClient", "D1Database", "WorkersKV",
    "database", "radar_database", "keyvalue",
]

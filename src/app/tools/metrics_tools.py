# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""metrics 域：站内点击使用埋点 D1，搜索表现使用 Search Console。"""

from __future__ import annotations

import time

from pydantic import BaseModel, Field

from src.app.tools.adapters.cloudflare import analytics_database
from src.app.tools.adapters.cloudflare.sql import Sql
from src.app.tools.adapters.metrics import gsc
from src.app.tools.base import RuntimeTool


class MetricsOps:
    """metrics 域只读埋点与 GSC。"""

    def click_stats(self, days=7):
        """按站点和事件类型统计指定时间窗内的埋点事件。"""
        since = int(time.time() * 1000) - days * 86400_000
        rows = analytics_database.query(Sql.SITE_EVENT_COUNTS, [since])
        by_site: dict[str, dict[str, int]] = {}
        total = 0
        for row in rows:
            site = row.get("site") or "(unknown)"
            event = row.get("event") or "(unknown)"
            count = int(row.get("cnt") or 0)
            by_site.setdefault(site, {})[event] = count
            total += count
        return {
            "range": {
                "since_ms": since,
                "until_ms": int(time.time() * 1000),
                "days": days,
            },
            "total_events": total,
            "by_site_event": rows,
            "by_site": by_site,
        }

    def search_analytics(self, days=7, dimensions=("page",)):
        return gsc.search_analytics(days=days, dimensions=tuple(dimensions))


class GetClickStatsTool(RuntimeTool):
    """按站点/天聚合最近 N 天埋点。"""

    tool_name = "get_click_stats"
    method = "click_stats"

    class Input(BaseModel):
        days: int = Field(7, description="回看天数，默认 7")


class GetSearchAnalyticsTool(RuntimeTool):
    """读取 Google Search Console 的点击/展示/排名。"""

    tool_name = "get_search_analytics"
    method = "search_analytics"
    fixed = {"dimensions": ("page",)}

    class Input(BaseModel):
        days: int = Field(7, description="回看天数，默认 7")

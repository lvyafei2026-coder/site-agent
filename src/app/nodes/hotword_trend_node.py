# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""趋势证据节点：抓 Google Trends  interest 曲线并落库，**不进提示词**。

与 SERP 节点同构（名单里有 trend 才会被连进子图），差别只在结论用途：
趋势数据写入 radar_term_analyses.trend_json，供 Console 展示，AI 这一轮不看它，
所以这里既不写 body 也不产硬证据。
"""

from __future__ import annotations

import logging
from typing import Any

from src.app.enums import HotwordStep
from src.app.graph.state import HotwordLoopState
from src.app.services.tool_service import tool_service

log = logging.getLogger(__name__)

STEP = HotwordStep.TREND.value   # 步骤名：名单、降级集合、evidence 键与工具路由都用它


def gather_trend(state: HotwordLoopState) -> dict[str, Any]:
    """补趋势证据：源级不可用就把本步关掉，其它步骤照常走。"""
    word = state["word"]
    degrade = state["degrade"]

    if STEP in degrade.disabled:
        log.warning("TREND node_skipped term=%r reason=source_disabled", word.get("term"))
        word["notice"] = "；".join(x for x in (
            word.get("notice"), "趋势未取到：本轮已跳过（源不可用）") if x)
        word["evidence"][STEP] = False
        return {"word": word}

    log.info("TREND node_started term=%r", word.get("term"))
    res = tool_service.execute_for_step(STEP, term=word["term"])
    if not res["ok"]:
        log.warning("TREND node_failed term=%r error=%s retryable=%s",
                    word.get("term"), res.get("error"), res.get("retryable"))
        word["notice"] = "；".join(x for x in (
            word.get("notice"), f"趋势未取到：{res['error']}") if x)
        word["evidence"][STEP] = False
        if res["retryable"] and degrade.disable(STEP):
            log.warning("趋势源不可用，后续词跳过这一步：%s", res["error"])
        return {"word": word}

    result = res["result"]
    if result.get("writeErrors"):
        word.setdefault("writeErrors", []).extend(result["writeErrors"])
    data = result.get("data") or {}
    points = data.get("points") or []
    valid_points = [
        point for point in points
        if isinstance(point, dict) and isinstance(point.get("v"), (int, float))
    ]
    summary = data.get("summary")
    has_chart = bool(result.get("ok") and len(valid_points) >= 5 and isinstance(summary, dict) and summary)

    word["evidence"][STEP] = has_chart
    if not has_chart:
        detail = result.get("error") or "趋势数据为空或不足，未生成有效趋势图"
        log.warning("TREND invalid_chart term=%r from_cache=%s point_count=%d valid_points=%d summary_type=%s summary=%r",
                    word.get("term"), result.get("fromCache"), len(points),
                    len(valid_points), type(summary).__name__, summary)
        word["notice"] = "；".join(x for x in (
            word.get("notice"), f"趋势未取到：{detail}") if x)
    if has_chart:
        log.info("TREND node_success term=%r from_cache=%s points=%d",
                 word.get("term"), result.get("fromCache"), len(valid_points))
    return {"word": word}

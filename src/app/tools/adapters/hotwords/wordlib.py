# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Radar 热词库读取：候选池、点名词条与人工判例统一来自 radar-db。"""

from __future__ import annotations

import re
from typing import Any

from . import d1

EXAMPLE_LIMIT = 8
_EXAMPLE_SKIP_RX = re.compile(r"搜索意图不是找工具|热度下降|趋势下降|未填原因")


def snapshot(status: str = "doing", limit: int = 40, light: bool = False) -> dict[str, Any]:
    return d1.snapshot(status=status, limit=limit, light=light)


def select_pending(seen: set[str]) -> dict[str, Any] | None:
    return d1.select_pending(seen)


def candidate_by_term(term: str) -> dict[str, Any] | None:
    return d1.candidate_by_term(term)


def pick_examples(rejected: list, limit: int = EXAMPLE_LIMIT) -> list[dict[str, str]]:
    """从人工不做记录中选少量高价值判例，按理由去重。"""
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    rows = sorted(
        (
            row for row in (rejected or [])
            if isinstance(row, dict)
            and row.get("rejected_source", row.get("source", "manual")) == "manual"
        ),
        key=lambda row: row.get("rejected_at") or row.get("at") or "",
        reverse=True,
    )
    for row in rows:
        term = str(row.get("term") or "").strip()
        reason = str(row.get("rejected_reason") or row.get("reason") or "").strip()
        if not term or len(reason) < 4 or _EXAMPLE_SKIP_RX.search(reason):
            continue
        normalized = re.sub(r"[\s，。；、,.;:：]+$", "", reason)
        if normalized in seen:
            continue
        seen.add(normalized)
        out.append({"term": term[:60], "reason": reason[:120]})
        if len(out) >= max(0, min(int(limit), 20)):
            break
    return out


def read_examples() -> list[dict[str, str]]:
    return pick_examples(d1.read_examples())

# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""热词分析结果写回：正文、分析状态与人工工作流状态统一存入 radar-db。"""

from __future__ import annotations

import logging
from typing import Any

from . import d1

log = logging.getLogger(__name__)


def write_result(item: dict[str, Any], text: str, hints: list[str] | None,
                 verdict: str, reason: str = "", model: str = "", prompt_version: str = "") -> dict[str, Any]:
    term = str(item.get("term") or "").strip()
    if not term:
        return {"status": "", "stoppedAfterTextFailure": True,
                "textChars": len(text), "textPreview": text[:200],
                "writes": [], "writeErrors": ["term required"]}

    try:
        result = d1.write_result(term, text, hints, verdict, reason, model, prompt_version)
    except Exception as exc:
        error = str(exc)[:300]
        log.exception("radar-db 分析结果写入失败 term=%s", term)
        try:
            d1.mark_analysis_failed(term, error)
        except Exception:
            log.exception("radar-db 分析失败状态写入失败 term=%s", term)
        return {
            "status": "", "stoppedAfterTextFailure": False,
            "textChars": len(text), "textPreview": text[:200],
            "writes": [], "writeErrors": [error],
        }

    return {
        "status": result.get("status") or "",
        "stoppedAfterTextFailure": False,
        "textChars": len(text),
        "textPreview": text[:200],
        "writes": [{"kind": "radar_term_analyses", "ok": True},
                   {"kind": "radar_term_status", "ok": True}],
        "writeErrors": [],
    }

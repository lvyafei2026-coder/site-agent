# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""SERP / Trends 取数：从 radar-db 读新鲜缓存，缺失或过期时现抓并写回。"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from src.app.observability.langsmith import note
from src.app.utils.source_errors import SourceUnavailable
from . import d1, scrape_serp, scrape_trend

log = logging.getLogger(__name__)

SERP_GAP_SEC = 1.5
_serp_lock = threading.Lock()
_last_serp_at = 0.0


def _cache_fresh(payload: dict[str, Any] | None, ttl_ms: int) -> bool:
    at = int((payload or {}).get("at") or 0)
    return bool(at and time.time() * 1000 - at < ttl_ms)


def _save(column: str, term: str, payload: dict[str, Any]) -> tuple[list[dict], list[str]]:
    try:
        d1.save_payload(term, column, payload)
        return [{"kind": column, "ok": True}], []
    except Exception as exc:
        error = str(exc)[:240]
        log.warning("Radar D1 缓存写入失败 term=%s column=%s: %s", term, column, error)
        return [{"kind": column, "ok": False}], [column]


def serp(term: str) -> dict[str, Any]:
    cached = d1.read_payload(term, "serp_json")
    if _cache_fresh(cached, d1.SERP_TTL_MS):
        return {
            "ok": True, "data": cached, "error": "", "fromCache": True,
            "engine": cached.get("engine", ""),
            "itemCount": len(cached.get("items") or []),
            "competition": cached.get("competition") or {},
            "writes": [], "writeErrors": [],
        }

    global _last_serp_at
    with _serp_lock:
        wait = _last_serp_at + SERP_GAP_SEC - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_serp_at = time.monotonic()

    try:
        result = scrape_serp.fetch_serp(term)
    except SourceUnavailable:
        raise
    except Exception as exc:
        log.warning("SERP 失败 %s: %s", term, exc)
        note(fetchError=str(exc)[:300])
        return {
            "ok": False, "data": None, "error": str(exc)[:120],
            "fromCache": False, "engine": "", "itemCount": 0,
            "competition": {}, "writes": [], "writeErrors": [],
        }

    note(engine=result.get("engine"), attempts=result.get("attempts") or [])
    competition = scrape_serp.score_competition(result["items"], term)
    payload = {
        "engine": result["engine"], "items": result["items"],
        "competition": competition, "at": int(time.time() * 1000),
    }
    writes, errors = _save("serp_json", term, payload)
    return {
        "ok": True, "data": payload, "error": "", "fromCache": False,
        "engine": payload["engine"], "itemCount": len(payload["items"]),
        "competition": competition, "writes": writes, "writeErrors": errors,
    }


def trend(term: str) -> dict[str, Any]:
    cached = d1.read_payload(term, "trend_json")
    if _cache_fresh(cached, d1.TREND_TTL_MS):
        return {
            "ok": True, "data": cached, "error": "", "fromCache": True,
            "pointCount": len(cached.get("points") or []),
            "writes": [], "writeErrors": [],
        }

    try:
        result = scrape_trend.fetch_interest(term)
    except SourceUnavailable:
        raise
    except Exception as exc:
        log.warning("TREND 失败 %s: %s", term, exc)
        note(fetchError=str(exc)[:300])
        return {
            "ok": False, "data": None, "error": str(exc)[:120],
            "fromCache": False, "pointCount": 0, "writes": [], "writeErrors": [],
        }

    note(attempts=result.get("attempts") or [],
         pointCount=len(result.get("points") or []),
         summary=result.get("summary") or {})
    payload = {
        "points": result["points"],
        "summary": result["summary"],
        "at": int(time.time() * 1000),
    }
    writes, errors = _save("trend_json", term, payload)
    return {
        "ok": True, "data": payload, "error": "", "fromCache": False,
        "pointCount": len(payload["points"]), "writes": writes, "writeErrors": errors,
    }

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
TREND_GAP_SEC = 15
TREND_COOLDOWN_SEC = 30 * 60
TREND_WAIT_LIMIT_SEC = 180


def _acquire_trend_slot(step: str) -> None:
    """每次 Google Trends HTTP 请求前原子预留全局请求时隙。"""
    deadline = time.monotonic() + TREND_WAIT_LIMIT_SEC
    while True:
        now = int(time.time() * 1000)
        rows = d1.radar_database.query("""
            INSERT INTO radar_source_control (source, next_allowed_at, cooldown_until)
            VALUES ('google-trends', ?, 0)
            ON CONFLICT(source) DO UPDATE SET
              next_allowed_at = excluded.next_allowed_at,
              updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE radar_source_control.cooldown_until <= ?
              AND radar_source_control.next_allowed_at <= ?
            RETURNING source
        """, [now + TREND_GAP_SEC * 1000, now, now])
        if rows:
            log.info("TREND slot_acquired step=%s wait_limit_sec=%d", step, TREND_WAIT_LIMIT_SEC)
            return
        state = d1.radar_database.query(
            "SELECT cooldown_until, next_allowed_at FROM radar_source_control WHERE source = 'google-trends'"
        )
        if state and int(state[0].get("cooldown_until") or 0) > now:
            remain = (int(state[0]["cooldown_until"]) - now) // 1000
            raise SourceUnavailable("google-trends", f"全局冷却中，约 {remain} 秒后恢复")
        if time.monotonic() >= deadline:
            raise SourceUnavailable("google-trends", f"{step} 请求排队超过 {TREND_WAIT_LIMIT_SEC} 秒")
        time.sleep(1)


def _cooldown_trend() -> None:
    until = int(time.time() * 1000) + TREND_COOLDOWN_SEC * 1000
    d1.radar_database.query("""
        INSERT INTO radar_source_control (source, next_allowed_at, cooldown_until, last_status)
        VALUES ('google-trends', 0, ?, 429)
        ON CONFLICT(source) DO UPDATE SET
          cooldown_until = MAX(radar_source_control.cooldown_until, excluded.cooldown_until),
          last_status = 429,
          updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    """, [until])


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


def _valid_trend_payload(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    points = payload.get("points")
    valid_points = [
        point for point in (points or [])
        if isinstance(point, dict) and isinstance(point.get("v"), (int, float))
    ]
    summary = payload.get("summary")
    return len(valid_points) >= 5 and isinstance(summary, dict) and bool(summary)


def trend(term: str) -> dict[str, Any]:
    cached = d1.read_payload(term, "trend_json")
    if _cache_fresh(cached, d1.TREND_TTL_MS) and _valid_trend_payload(cached):
        log.info("TREND cache_hit term=%r points=%d", term, len(cached.get("points") or []))
        return {
            "ok": True, "data": cached, "error": "", "fromCache": True,
            "pointCount": len(cached.get("points") or []),
            "writes": [], "writeErrors": [],
        }

    if cached and _cache_fresh(cached, d1.TREND_TTL_MS):
        log.warning("TREND invalid_cache term=%r points=%d summary=%r; refetching",
                    term, len(cached.get("points") or []), cached.get("summary"))
    else:
        log.info("TREND cache_miss term=%r; acquiring global slot", term)
    try:
        result = scrape_trend.fetch_interest(
            term, before_request=lambda step: _acquire_trend_slot(step)
        )
    except SourceUnavailable as exc:
        log.warning("TREND source_unavailable term=%r source=%s error=%s attempts=%s",
                    term, exc.source, str(exc), exc.attempts)
        if any(int(item.get("status") or 0) == 429 for item in exc.attempts):
            _cooldown_trend()
            log.error("TREND global_cooldown_started term=%r duration_sec=%d",
                      term, TREND_COOLDOWN_SEC)
        raise
    except Exception as exc:
        log.exception("TREND unexpected_failure term=%r", term)
        note(fetchError=str(exc)[:300])
        return {
            "ok": False, "data": None, "error": str(exc)[:120],
            "fromCache": False, "pointCount": 0, "writes": [], "writeErrors": [],
        }

    log.info("TREND fetched term=%r points=%d summary=%s attempts=%s",
             term, len(result.get("points") or []), bool(result.get("summary")),
             result.get("attempts") or [])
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

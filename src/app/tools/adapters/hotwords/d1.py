# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Radar 热词业务数据访问层：唯一读写 radar-db。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from src.app.enums import CandidateStatus, CurationStatus, HintName
from src.app.tools.adapters.cloudflare import radar_database

HINT_NAMES = {item.value for item in HintName}
DAY_MS = 86400000
SERP_TTL_MS = 7 * DAY_MS
TREND_TTL_MS = 3 * DAY_MS


def term_key(value: Any) -> str:
    return " ".join(str(value or "").lower().split())


def _json(value: Any, fallback: Any = None) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _num(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _ms(value: Any) -> int:
    if not value:
        return 0
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError):
        return 0


def _meta() -> dict[str, Any]:
    rows = radar_database.query("""
        SELECT run_id, status, started_at, finished_at, geo_count, term_count,
               error_message, metadata_json
        FROM radar_runs ORDER BY started_at DESC LIMIT 1
    """)
    if not rows:
        return {}
    row = rows[0]
    meta = _json(row.get("metadata_json"), {})
    terms = radar_database.query("SELECT COUNT(*) AS n FROM radar_terms")
    candidates = radar_database.query("""
        SELECT COUNT(*) AS n
        FROM radar_candidates c
        JOIN radar_terms t ON t.term_id = c.term_id
        LEFT JOIN radar_term_status s ON s.term_id = t.term_id
        LEFT JOIN radar_term_analyses a ON a.term_id = t.term_id
        WHERE c.is_active = 1
          AND COALESCE(s.status, 'new') = 'new'
          AND COALESCE(s.is_favorite, 0) = 0
          AND COALESCE(s.tag, '') = ''
          AND s.rejected_at IS NULL
          AND COALESCE(a.status, '') <> 'completed'
    """)
    return {
        **meta,
        "runId": row.get("run_id"),
        "status": row.get("status"),
        "updated": row.get("finished_at") or row.get("started_at") or "",
        "updatedMs": _ms(row.get("finished_at") or row.get("started_at")),
        "geosOk": int(row.get("geo_count") or 0),
        "termsCount": int(terms[0].get("n") or 0) if terms else 0,
        "candCount": int(candidates[0].get("n") or 0) if candidates else 0,
        "error": row.get("error_message") or "",
    }


def _project(row: dict[str, Any]) -> dict[str, Any]:
    hints = _json(row.get("hints_override_json"), None)
    if hints is None:
        hints = _json(row.get("signals_json"), _json(row.get("hints_json"), []))
    geos = _json(row.get("candidate_geos_json"), None)
    if geos is None:
        geos = _json(row.get("geos_json"), [])
    related = _json(row.get("candidate_related_json"), None)
    if related is None:
        related = _json(row.get("related_json"), [])
    traffic = row.get("candidate_traffic")
    if traffic is None:
        traffic = row.get("latest_traffic")
    return {
        "key": row.get("term_key") or term_key(row.get("term")),
        "term": str(row.get("term") or "")[:120],
        "related": related[:6] if isinstance(related, list) else [],
        "hints": hints[:6] if isinstance(hints, list) else [],
        "geos": geos[:16] if isinstance(geos, list) else [],
        "geoCount": int(row.get("geo_count") or row.get("total_geo_count") or 0),
        "traffic": _num(traffic),
        "count": int(row.get("candidate_rounds") or row.get("survival_rounds") or 1),
        "score": int(float(row.get("score") or row.get("signal_score") or 0)),
        "src": str(row.get("source") or "trends"),
        "status": (CurationStatus.SAVED.value if row.get("is_favorite") and row.get("status") in {"new", "watching"}
                  else CandidateStatus.DOING.value if row.get("status") in {None, "new"}
                  else row.get("status")),
        "isFavorite": bool(row.get("is_favorite")),
        "tag": row.get("tag") or "",
        "analysisStatus": row.get("analysis_status") or "",
        "analysis": row.get("result_json") or "",
        "serp": _json(row.get("serp_json"), None),
        "trend": _json(row.get("trend_json"), None),
    }


_BASE_SELECT = """
    SELECT t.term_id, t.term_key, t.term, t.latest_traffic, t.total_geo_count,
      t.geos_json, t.hints_json, t.related_json, t.source, t.signal_score,
      c.score, c.signals_json, c.geos_json AS candidate_geos_json,
      c.related_json AS candidate_related_json, c.traffic AS candidate_traffic,
      c.geo_count, c.survival_rounds AS candidate_rounds,
      s.status, s.is_favorite, s.tag, s.rejected_at, s.rejected_reason,
      s.rejected_source, s.hints_override_json,
      a.status AS analysis_status, a.result_json, a.serp_json, a.trend_json
    FROM radar_terms t
    LEFT JOIN radar_candidates c ON c.term_id = t.term_id
    LEFT JOIN radar_term_status s ON s.term_id = t.term_id
    LEFT JOIN radar_term_analyses a ON a.term_id = t.term_id
"""


def snapshot(status: str = CandidateStatus.DOING.value, limit: int = 40,
             light: bool = False) -> dict[str, Any]:
    params: list[Any] = []
    if status == CandidateStatus.DOING.value:
        where = """
          WHERE c.is_active = 1
            AND COALESCE(s.status, 'new') = 'new'
            AND COALESCE(s.is_favorite, 0) = 0
            AND COALESCE(s.tag, '') = ''
            AND s.rejected_at IS NULL
            AND COALESCE(a.status, '') <> 'completed'
        """
        order = "ORDER BY c.score DESC, c.last_seen_at DESC"
    else:
        where = "WHERE s.status = ? AND s.is_favorite = 1"
        params.append(status)
        order = "ORDER BY s.updated_at DESC"
    sql = _BASE_SELECT + where + " " + order
    if limit > 0:
        sql += " LIMIT ?"
        params.append(limit)
    rows = radar_database.query(sql, params)
    items = [_project(row) for row in rows]
    interests = {}
    if not light:
        interests = {
            item["key"]: _json(row.get("trend_json"), {})
            for item, row in zip(items, rows) if row.get("trend_json")
        }
    return {"items": items, "meta": _meta(), "interests": interests}


def select_pending(seen: set[str]) -> dict[str, Any] | None:
    params: list[Any] = []
    exclude = ""
    keys = sorted({term_key(item) for item in seen if term_key(item)})
    if keys:
        exclude = f"AND t.term_key NOT IN ({','.join('?' for _ in keys)})"
        params.extend(keys)
    rows = radar_database.query(
        _BASE_SELECT + """
        WHERE c.is_active = 1
          AND COALESCE(s.status, 'new') = 'new'
          AND COALESCE(s.is_favorite, 0) = 0
          AND COALESCE(s.tag, '') = ''
          AND s.rejected_at IS NULL
          AND COALESCE(a.status, '') <> 'completed'
        """ + exclude + """
        ORDER BY c.score DESC, c.last_seen_at DESC LIMIT 1
        """,
        params,
    )
    return _project(rows[0]) if rows else None


def candidate_by_term(term: str) -> dict[str, Any] | None:
    key = term_key(term)
    if not key:
        return None
    rows = radar_database.query(_BASE_SELECT + " WHERE t.term_key = ? LIMIT 1", [key])
    return _project(rows[0]) if rows else None


def analysis_text(term: str) -> str:
    key = term_key(term)
    if not key:
        return ""
    rows = radar_database.query("""
        SELECT a.result_json
        FROM radar_term_analyses a
        JOIN radar_terms t ON t.term_id = a.term_id
        WHERE t.term_key = ? LIMIT 1
    """, [key])
    return str(rows[0].get("result_json") or "") if rows else ""


def todo_rows(limit: int = 1000) -> list[dict[str, Any]]:
    return radar_database.query("""
        SELECT t.term_id, t.term_key, t.term, s.status, s.updated_at
        FROM radar_term_status s
        JOIN radar_terms t ON t.term_id = s.term_id
        WHERE s.status = 'todo' AND s.is_favorite = 1 AND s.rejected_at IS NULL
        ORDER BY s.updated_at ASC
        LIMIT ?
    """, [max(1, min(int(limit), 1000))])


def todo_count() -> int:
    rows = radar_database.query("""
        SELECT COUNT(*) AS n
        FROM radar_term_status
        WHERE status = 'todo' AND is_favorite = 1 AND rejected_at IS NULL
    """)
    return int(rows[0].get("n") or 0) if rows else 0


def read_examples() -> list[dict[str, str]]:
    rows = radar_database.query("""
        SELECT t.term, s.rejected_reason, s.rejected_source, s.rejected_at
        FROM radar_term_status s
        JOIN radar_terms t ON t.term_id = s.term_id
        WHERE s.rejected_at IS NOT NULL AND s.rejected_source = 'manual'
        ORDER BY s.updated_at DESC LIMIT 100
    """)
    return [
        {"term": str(row.get("term") or "")[:60],
         "reason": str(row.get("rejected_reason") or "")[:120]}
        for row in rows if row.get("term") and row.get("rejected_reason")
    ]


def read_payload(term: str, column: str) -> Any:
    if column not in {"serp_json", "trend_json"}:
        raise ValueError("unsupported analysis payload")
    rows = radar_database.query(
        f"""SELECT a.{column} AS payload FROM radar_term_analyses a
            JOIN radar_terms t ON t.term_id = a.term_id
            WHERE t.term_key = ? LIMIT 1""",
        [term_key(term)],
    )
    return _json(rows[0].get("payload")) if rows else None


def save_payload(term: str, column: str, payload: dict[str, Any]) -> None:
    if column not in {"serp_json", "trend_json"}:
        raise ValueError("unsupported analysis payload")
    radar_database.execute(
        f"""INSERT INTO radar_term_analyses (term_id, {column})
            SELECT term_id, ? FROM radar_terms WHERE term_key = ?
            ON CONFLICT(term_id) DO UPDATE SET {column} = excluded.{column}""",
        [json.dumps(payload, ensure_ascii=False), term_key(term)],
    )


def _set_hints(term: str, hints: list[str]) -> None:
    clean = [str(value) for value in hints if str(value) in HINT_NAMES][:3]
    radar_database.execute("""
        INSERT INTO radar_term_status (term_id, hints_override_json)
        SELECT term_id, ? FROM radar_terms WHERE term_key = ?
        ON CONFLICT(term_id) DO UPDATE SET hints_override_json = excluded.hints_override_json
    """, [json.dumps(clean, ensure_ascii=False), term_key(term)])


def _set_verdict_status(term: str, verdict: str, reason: str) -> str:
    key = term_key(term)
    now = _now()
    if verdict == "做":
        radar_database.execute("""
            INSERT INTO radar_term_status (term_id, status, is_favorite)
            SELECT term_id, 'todo', 1 FROM radar_terms WHERE term_key = ?
            ON CONFLICT(term_id) DO UPDATE SET
              status = CASE
                WHEN radar_term_status.rejected_source = 'manual'
                  OR radar_term_status.status IN ('wip', 'live', 'parked', 'done', 'ignored')
                THEN radar_term_status.status ELSE 'todo' END,
              is_favorite = CASE
                WHEN radar_term_status.rejected_source = 'manual'
                  OR radar_term_status.status IN ('wip', 'live', 'parked', 'done', 'ignored')
                THEN radar_term_status.is_favorite ELSE 1 END,
              rejected_at = CASE WHEN radar_term_status.rejected_source = 'manual'
                                 THEN radar_term_status.rejected_at ELSE NULL END,
              rejected_reason = CASE WHEN radar_term_status.rejected_source = 'manual'
                                     THEN radar_term_status.rejected_reason ELSE NULL END,
              rejected_source = CASE WHEN radar_term_status.rejected_source = 'manual'
                                     THEN radar_term_status.rejected_source ELSE NULL END
        """, [key])
        return CurationStatus.TODO.value

    if verdict == "不做":
        radar_database.execute("""
            INSERT INTO radar_term_status (
              term_id, status, is_favorite, rejected_at, rejected_reason, rejected_source
            )
            SELECT term_id, 'new', 0, ?, ?, 'ai'
            FROM radar_terms WHERE term_key = ?
            ON CONFLICT(term_id) DO UPDATE SET
              rejected_at = CASE WHEN radar_term_status.rejected_source = 'manual'
                                 THEN radar_term_status.rejected_at ELSE excluded.rejected_at END,
              rejected_reason = CASE WHEN radar_term_status.rejected_source = 'manual'
                                     THEN radar_term_status.rejected_reason ELSE excluded.rejected_reason END,
              rejected_source = CASE WHEN radar_term_status.rejected_source = 'manual'
                                     THEN radar_term_status.rejected_source ELSE 'ai' END,
              status = CASE
                WHEN radar_term_status.rejected_source = 'manual' THEN radar_term_status.status
                WHEN radar_term_status.status IN ('new', 'watching', 'todo') THEN 'new'
                ELSE radar_term_status.status END,
              is_favorite = CASE
                WHEN radar_term_status.rejected_source = 'manual' THEN radar_term_status.is_favorite
                WHEN radar_term_status.status IN ('new', 'watching', 'todo') THEN 0
                ELSE radar_term_status.is_favorite END
        """, [now, reason or "AI 判定不做", key])
        return "rejected"
    return ""


def _write_analysis(term: str, text: str, verdict: str, model: str,
                    prompt_version: str) -> None:
    now = _now()
    key = term_key(term)
    radar_database.execute("""
        INSERT INTO radar_term_analyses (
          term_id, status, verdict, summary, result_json, model,
          prompt_version, result_version, started_at, completed_at
        )
        SELECT term_id, 'running', ?, ?, ?, ?, ?, 'v1', ?, NULL
        FROM radar_terms WHERE term_key = ?
        ON CONFLICT(term_id) DO UPDATE SET
          status = 'running', verdict = excluded.verdict,
          summary = excluded.summary, result_json = excluded.result_json,
          model = excluded.model, prompt_version = excluded.prompt_version,
          result_version = excluded.result_version,
          started_at = excluded.started_at, completed_at = NULL,
          error_message = NULL
    """, [verdict or None, text[:500], text, model or None,
          prompt_version or None, now, key])


def write_result(term: str, text: str, hints: list[str] | None,
                 verdict: str, reason: str = "", model: str = "",
                 prompt_version: str = "") -> dict[str, Any]:
    """正文、人工状态、分析状态与提示词版本写入同一 D1。"""
    key = term_key(term)
    if not key:
        raise ValueError("term required")
    _write_analysis(term, text, verdict, model, prompt_version)
    if hints is not None:
        _set_hints(term, hints)
    status = _set_verdict_status(term, verdict, reason)
    now = _now()
    radar_database.execute("""
        UPDATE radar_term_analyses
        SET status = 'completed', completed_at = ?, error_message = NULL
        WHERE term_id = (SELECT term_id FROM radar_terms WHERE term_key = ?)
    """, [now, key])
    return {"status": status, "textChars": len(text)}


def mark_analysis_failed(term: str, error: str) -> None:
    radar_database.execute("""
        UPDATE radar_term_analyses
        SET status = 'failed', error_message = ?, completed_at = ?
        WHERE term_id = (SELECT term_id FROM radar_terms WHERE term_key = ?)
    """, [str(error)[:1000], _now(), term_key(term)])

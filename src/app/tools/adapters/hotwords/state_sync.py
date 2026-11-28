# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""把 agent_pages 的建页进度同步到 radar_term_status。"""

from __future__ import annotations

import time
from typing import Any, Optional

from src.app.enums import PageQueryMode, PageStatus
from src.app.tools.adapters.cloudflare import database, radar_database
from src.app.tools.adapters.cloudflare.sql import PAGE_QUERIES

_RANK = {"watching": 0, "todo": 1, "wip": 2, "live": 3}
_TARGET = {
    PageStatus.PLANNED.value: "wip",
    PageStatus.GENERATED.value: "live",
    PageStatus.DEPLOYED.value: "live",
    PageStatus.INDEXED.value: "live",
    PageStatus.VERIFIED.value: "live",
}
_MAX_ROWS = 1000


def norm_term(term: Any) -> str:
    return " ".join(str(term or "").replace("-", " ").replace("_", " ").lower().split())


def project(rows: list[dict], saved: list[dict]) -> tuple[list[dict], list[dict]]:
    targets: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        key = norm_term(row.get("keyword"))
        target = _TARGET.get(str(row.get("status") or ""))
        if key and target and _RANK[target] > _RANK.get(targets.get(key, ""), -1):
            targets[key] = target

    updated_at = int(time.time() * 1000)
    output, changes = [], []
    for item in saved if isinstance(saved, list) else []:
        key = norm_term(item.get("term") or item.get("key"))
        target = targets.get(key)
        current = str(item.get("status") or "watching")
        if target and current != "parked" and _RANK[target] > _RANK.get(current, -1):
            item = {**item, "status": target, "updatedAt": updated_at}
            changes.append({"term": item.get("term") or "", "key": key,
                            "from": current, "to": target})
        output.append(item)
    return output, changes


def read_ledger() -> list[dict]:
    query = PAGE_QUERIES[PageQueryMode.ALL.value]
    return database.query(f"{query.sql} LIMIT ?", [_MAX_ROWS])


def _saved_rows() -> list[dict]:
    return radar_database.query("""
        SELECT t.term_id, t.term_key, t.term, s.status
        FROM radar_term_status s
        JOIN radar_terms t ON t.term_id = s.term_id
        WHERE s.is_favorite = 1 AND s.rejected_at IS NULL
    """)


def sync(rows: Optional[list[dict]] = None) -> dict:
    source = read_ledger() if rows is None else rows
    saved = _saved_rows()
    projected, changes = project(source, saved)
    for item in projected:
        if item.get("status") in {"wip", "live"}:
            radar_database.execute("""
                UPDATE radar_term_status
                SET status = ?
                WHERE term_id = ? AND is_favorite = 1
                  AND status <> 'parked'
            """, [item["status"], item["term_id"]])
    return {"ok": True, "updated": len(changes), "changes": changes}


def mark(terms: list[str], status: str) -> dict:
    if status not in {"wip", "live"}:
        return {"ok": False, "updated": 0, "changes": []}
    changes = []
    for term in terms:
        key = norm_term(term)
        row = radar_database.query("""
            SELECT t.term, s.status, s.term_id
            FROM radar_terms t JOIN radar_term_status s ON s.term_id = t.term_id
            WHERE t.term_key = ? AND s.is_favorite = 1
            LIMIT 1
        """, [key])
        if not row:
            continue
        current = row[0].get("status") or "watching"
        if current == "parked" or _RANK.get(status, 0) <= _RANK.get(current, -1):
            continue
        radar_database.execute(
            "UPDATE radar_term_status SET status = ? WHERE term_id = ?",
            [status, row[0]["term_id"]],
        )
        changes.append({"term": row[0]["term"], "key": key, "from": current, "to": status})
    return {"ok": True, "updated": len(changes), "changes": changes}


_PAGE_STATUS_OF = {"wip": PageStatus.PLANNED.value, "live": PageStatus.DEPLOYED.value}

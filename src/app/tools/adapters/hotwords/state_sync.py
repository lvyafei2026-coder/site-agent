# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""把 agent_pages 的建页进度同步到 radar_term_status。"""

from __future__ import annotations

import time
from typing import Any, Optional

from src.app.enums import CurationStatus, PageQueryMode, PageStatus
from src.app.tools.adapters.cloudflare import database, radar_database
from . import d1
from src.app.tools.adapters.cloudflare.sql import PAGE_QUERIES

_RANK = {
    CurationStatus.NEW.value: -1,
    CurationStatus.WATCHING.value: 0,
    CurationStatus.TODO.value: 1,
    CurationStatus.WIP.value: 2,
    CurationStatus.LIVE.value: 3,
    CurationStatus.PARKED.value: 4,
    CurationStatus.DONE.value: 4,
    CurationStatus.IGNORED.value: 4,
}
_TARGET = {
    PageStatus.PLANNED.value: CurationStatus.WIP.value,
    PageStatus.GENERATED.value: CurationStatus.LIVE.value,
    PageStatus.DEPLOYED.value: CurationStatus.LIVE.value,
    PageStatus.INDEXED.value: CurationStatus.LIVE.value,
    PageStatus.VERIFIED.value: CurationStatus.LIVE.value,
}
_MAX_ROWS = 1000


def norm_term(term: Any) -> str:
    return " ".join(str(term or "").replace("-", " ").replace("_", " ").lower().split())


def project(rows: list[dict], favorites: list[dict]) -> tuple[list[dict], list[dict]]:
    targets: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        key = norm_term(row.get("keyword"))
        target = _TARGET.get(str(row.get("status") or ""))
        if key and target and _RANK[target] > _RANK.get(targets.get(key, ""), -1):
            targets[key] = target

    updated_at = int(time.time() * 1000)
    output, changes = [], []
    for item in favorites if isinstance(favorites, list) else []:
        key = norm_term(item.get("term") or item.get("key"))
        target = targets.get(key)
        current = str(item.get("status") or CurationStatus.WATCHING.value)
        if target and current not in {CurationStatus.PARKED.value, CurationStatus.DONE.value, CurationStatus.IGNORED.value} and _RANK[target] > _RANK.get(current, -1):
            item = {**item, "status": target, "updatedAt": updated_at}
            changes.append({"term": item.get("term") or "", "key": key,
                            "term_id": item.get("term_id"), "from": current, "to": target})
        output.append(item)
    return output, changes


def read_ledger() -> list[dict]:
    query = PAGE_QUERIES[PageQueryMode.ALL.value]
    return database.query(f"{query.sql} LIMIT ?", [_MAX_ROWS])


def _favorite_rows() -> list[dict]:
    return radar_database.query("""
        SELECT t.term_id, t.term_key, t.term, s.status
        FROM radar_term_status s
        JOIN radar_terms t ON t.term_id = s.term_id
        WHERE s.is_favorite = 1 AND s.rejected_at IS NULL
    """)


def sync(rows: Optional[list[dict]] = None) -> dict:
    source = read_ledger() if rows is None else rows
    favorites = _favorite_rows()
    projected, changes = project(source, favorites)
    for change in changes:
        radar_database.execute(
            "UPDATE radar_term_status SET status = ? WHERE term_id = ? AND is_favorite = 1 AND rejected_at IS NULL AND status = ?",
            [change["to"], change["term_id"], change["from"]],
        )
    return {"ok": True, "updated": len(changes), "changes": changes}


def mark(terms: list[str], status: str) -> dict:
    if status not in {CurationStatus.WIP.value, CurationStatus.LIVE.value}:
        return {"ok": False, "updated": 0, "changes": []}
    changes = []
    for term in terms:
        key = d1.term_key(term)
        row = radar_database.query("""
            SELECT t.term, s.status, s.term_id
            FROM radar_terms t JOIN radar_term_status s ON s.term_id = t.term_id
            WHERE t.term_key = ? AND s.is_favorite = 1
              AND s.rejected_at IS NULL
            LIMIT 1
        """, [key])
        if not row:
            continue
        current = row[0].get("status") or CurationStatus.WATCHING.value
        if current in {CurationStatus.PARKED.value, CurationStatus.DONE.value, CurationStatus.IGNORED.value} or _RANK.get(status, 0) <= _RANK.get(current, -1):
            continue
        radar_database.execute(
            "UPDATE radar_term_status SET status = ? WHERE term_id = ? AND is_favorite = 1 AND rejected_at IS NULL AND status = ?",
            [status, row[0]["term_id"], current],
        )
        changes.append({"term": row[0]["term"], "key": key, "from": current, "to": status})
    return {"ok": True, "updated": len(changes), "changes": changes}



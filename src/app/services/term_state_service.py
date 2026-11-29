# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""建页与排产完成后，同步 Radar 的词条状态。"""

from __future__ import annotations

from collections.abc import Callable

from src.app.enums import CurationStatus
from src.app.tools.adapters.hotwords import state_sync
from src.app.utils.logger import get_logger

log = get_logger(__name__)


def _safe(action: Callable[[], dict], event: str) -> dict:
    try:
        out = action()
    except Exception as exc:
        log.warning(event, extra={"error": str(exc)})
        return {"ok": False, "updated": 0, "changes": [], "error": str(exc)}
    if not out.get("ok"):
        log.warning(event, extra={"error": out.get("error", ""),
                                  "updated": out.get("updated", 0)})
    return out


def after_plan(terms: list[str]) -> dict:
    names = [str(term) for term in terms if str(term or "").strip()]
    if not names:
        return {"ok": True, "updated": 0, "changes": []}
    return _safe(lambda: state_sync.mark(names, CurationStatus.WIP.value),
                 "term_state_after_plan_failed")


def after_push(term: str) -> dict:
    if not str(term or "").strip():
        return {"ok": True, "updated": 0, "changes": []}
    return _safe(lambda: state_sync.mark([str(term)], CurationStatus.LIVE.value),
                 "term_state_after_push_failed")


def reconcile() -> dict:
    return _safe(state_sync.sync, "term_state_reconcile_failed")

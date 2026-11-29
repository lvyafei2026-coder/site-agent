# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Agent 建页台账到 radar_term_status 的 D1 状态闭环。"""

import src.app.tools.adapters.hotwords.state_sync as ss
from src.app.tools.adapters.hotwords import state_sync


def test_norm_term_folds_hyphen_and_slug():
    assert ss.norm_term("is-it-black-friday-today") == ss.norm_term("Is It Black Friday Today")
    assert ss.norm_term("when_is_next_friday") == ss.norm_term("when is next friday")


def test_project_planned_to_wip_and_deployed_to_live():
    saved = [
        {"term": "when is the next friday the 13th", "status": "todo"},
        {"term": "is it black friday today", "status": "todo"},
        {"term": "unrelated term", "status": "todo"},
    ]
    rows = [
        {"keyword": "when is the next friday the 13th", "status": "planned"},
        {"keyword": "is-it-black-friday-today", "status": "deployed"},
    ]
    out, changes = ss.project(rows, saved)
    by_term = {x["term"]: x["status"] for x in out}
    assert by_term["when is the next friday the 13th"] == "wip"
    assert by_term["is it black friday today"] == "live"
    assert by_term["unrelated term"] == "todo"
    assert len(changes) == 2


def test_project_never_downgrades_or_unparks():
    curated = [
        {"term": "a term", "status": "live"},
        {"term": "b term", "status": "wip"},
        {"term": "c term", "status": "parked"},
        {"term": "d term", "status": "done"},
        {"term": "e term", "status": "ignored"},
    ]
    rows = [
        {"keyword": "a term", "status": "planned"},
        {"keyword": "b term", "status": "todo"},
        {"keyword": "c term", "status": "deployed"},
        {"keyword": "d term", "status": "deployed"},
        {"keyword": "e term", "status": "deployed"},
    ]
    out, changes = ss.project(rows, curated)
    assert [x["status"] for x in out] == ["live", "wip", "parked", "done", "ignored"]
    assert changes == []


def test_project_skips_failed_and_unknown_status():
    saved = [{"term": "a term", "status": "todo"}, {"term": "b term", "status": "todo"}]
    rows = [
        {"keyword": "a term", "status": "failed"},
        {"keyword": "b term", "status": "weird"},
    ]
    out, changes = ss.project(rows, saved)
    assert changes == []
    assert [x["status"] for x in out] == ["todo", "todo"]


def test_project_does_not_create_new_words():
    out, changes = ss.project([{"keyword": "never saved", "status": "deployed"}],
                              [{"term": "other", "status": "todo"}])
    assert len(out) == 1 and out[0]["term"] == "other"
    assert changes == []


def test_project_prefers_later_status_across_rows():
    saved = [{"term": "a term", "status": "todo"}]
    rows = [
        {"keyword": "a term", "status": "planned"},
        {"keyword": "a-term", "status": "deployed"},
    ]
    out, changes = ss.project(rows, saved)
    assert out[0]["status"] == "live"
    assert changes[0]["to"] == "live"


def test_sync_writes_only_changed_statuses_to_d1(fake_radar, monkeypatch):
    fake_radar.add_term("a term")
    fake_radar.set_status("a term", status="todo", is_favorite=1)
    fake_radar.add_term("b term")
    fake_radar.set_status("b term", status="todo", is_favorite=1)

    rows = [{"keyword": "a term", "status": "planned"}]
    out = ss.sync(rows)
    assert out["ok"] is True and out["updated"] == 1
    assert fake_radar.statuses["a term"]["status"] == "wip"
    assert fake_radar.statuses["b term"]["status"] == "todo"

    before = len(fake_radar.executes)
    out2 = ss.sync(rows)
    assert out2["updated"] == 0
    assert len(fake_radar.executes) == before


def test_mark_updates_manual_status_in_d1(fake_radar):
    fake_radar.add_term("a term")
    fake_radar.set_status("a term", status="todo", is_favorite=1)

    out = ss.mark(["a term"], "live")
    assert out["ok"] is True and out["updated"] == 1
    assert fake_radar.statuses["a term"]["status"] == "live"


def test_mark_uses_radar_term_key_for_hyphenated_terms(fake_radar):
    fake_radar.add_term("is-it-black-friday-today")
    fake_radar.set_status("is-it-black-friday-today", status="todo", is_favorite=1)

    out = ss.mark(["is-it-black-friday-today"], "wip")

    assert out["updated"] == 1
    assert fake_radar.statuses["is-it-black-friday-today"]["status"] == "wip"
    assert fake_radar.queries[-1][1] == ["is-it-black-friday-today"]


def test_read_ledger_uses_agent_database(monkeypatch):
    class FakeDatabase:
        def query(self, sql, params):
            assert "agent_pages" in sql
            assert params == [1000]
            return [{"keyword": "a term", "status": "planned"}]

    monkeypatch.setattr(state_sync, "database", FakeDatabase())
    assert ss.read_ledger() == [{"keyword": "a term", "status": "planned"}]


def test_sync_term_status_tool_is_registered():
    from src.app.tools.registry import tool_registry
    tool = tool_registry.get("sync_term_status")
    assert tool is not None
    assert tool.kind == "ledger"


def test_term_state_service_catches_after_plan_errors(monkeypatch):
    from src.app.services import term_state_service

    def broken(*args, **kwargs):
        raise RuntimeError("D1 unavailable")

    monkeypatch.setattr(term_state_service.state_sync, "mark", broken)
    out = term_state_service.after_plan(["a term"])

    assert out == {
        "ok": False, "updated": 0, "changes": [], "error": "D1 unavailable"
    }


def test_term_state_service_catches_after_push_errors(monkeypatch):
    from src.app.services import term_state_service

    def broken(*args, **kwargs):
        raise RuntimeError("D1 unavailable")

    monkeypatch.setattr(term_state_service.state_sync, "mark", broken)
    out = term_state_service.after_push("a term")

    assert out == {
        "ok": False, "updated": 0, "changes": [], "error": "D1 unavailable"
    }


def test_term_state_service_catches_reconcile_errors(monkeypatch):
    from src.app.services import term_state_service

    def broken():
        raise RuntimeError("D1 unavailable")

    monkeypatch.setattr(term_state_service.state_sync, "sync", broken)
    out = term_state_service.reconcile()

    assert out == {
        "ok": False, "updated": 0, "changes": [], "error": "D1 unavailable"
    }


def test_mark_does_not_update_manually_rejected_favorite(fake_radar):
    fake_radar.add_term("rejected term")
    fake_radar.set_status(
        "rejected term", status="todo", is_favorite=1,
        rejected_at="2026-11-28T00:00:00Z",
        rejected_reason="manual reject", rejected_source="manual",
    )

    out = ss.mark(["rejected term"], "live")

    assert out["updated"] == 0
    status = fake_radar.statuses["rejected term"]
    assert status["status"] == "todo"
    assert status["is_favorite"] == 1
    assert status["rejected_source"] == "manual"

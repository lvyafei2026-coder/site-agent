# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Radar D1 adapter tests: analysis writes, prompt versions, and todo reads."""

from src.app.tools.adapters.hotwords import d1


def test_analysis_text_reads_radar_term_analyses(fake_radar):
    fake_radar.add_term("AI Cake")
    fake_radar.set_analysis("AI Cake", result_json="1) Intent\\nSalary calculator tool.")
    assert d1.analysis_text("  AI   Cake ") == "1) Intent\\nSalary calculator tool."
    assert d1.analysis_text("unknown") == ""
    assert "JOIN radar_terms t ON t.term_id = a.term_id" in fake_radar.queries[0][0]


def test_todo_queue_reads_term_status_not_kv(fake_radar):
    fake_radar.add_term("AI Cake")
    fake_radar.set_status("AI Cake", status="todo", is_favorite=1)
    rows = d1.todo_rows()
    assert rows[0]["term"] == "AI Cake"
    assert d1.todo_count() == 1
    sql = fake_radar.queries[0][0]
    assert "s.is_favorite = 1" in sql
    assert "s.rejected_at IS NULL" in sql
    assert "ORDER BY s.updated_at ASC" in sql


def test_candidate_snapshot_and_meta_exclude_curated_terms(fake_radar):
    fake_radar.add_term("AI Cake")
    fake_radar.add_candidate("AI Cake")
    fake_radar.runs = [{
        "run_id": "run-1", "status": "completed",
        "started_at": "2026-11-28T00:00:00.000Z",
        "finished_at": "2026-11-28T00:01:00.000Z",
        "geo_count": 1, "term_count": 1, "metadata_json": "{}",
    }]
    before = d1.snapshot(status="doing")
    assert len(before["items"]) == 1
    assert before["meta"]["candCount"] == 1

    fake_radar.set_status("AI Cake", status="todo", is_favorite=1)
    after = d1.snapshot(status="doing")
    assert after["items"] == []
    assert after["meta"]["candCount"] == 0
    snapshot_sql = next(sql for sql, _ in fake_radar.queries if "FROM radar_terms t" in sql and "LEFT JOIN radar_candidates c" in sql)
    assert "COALESCE(s.status, 'new') = 'new'" in snapshot_sql
    assert "s.rejected_at IS NULL" in snapshot_sql
    meta_sql = next(sql for sql, _ in fake_radar.queries if "FROM radar_candidates c" in sql)
    assert "LEFT JOIN radar_term_status s" in meta_sql
    assert "COALESCE(s.status, 'new') = 'new'" in meta_sql
    assert "s.rejected_at IS NULL" in meta_sql
    assert "COALESCE(a.status, '') <> 'completed'" in meta_sql


def test_write_result_persists_prompt_version_and_analysis(fake_radar):
    fake_radar.add_term("AI Cake")
    result = d1.write_result(
        "AI Cake", "Complete analysis body", ["工具查询"],
        "做", reason="", model="gpt-test", prompt_version="v3",
    )
    insert_sql, insert_params = fake_radar.executes[0]
    assert "prompt_version" in insert_sql
    assert insert_params[4] == "v3"
    assert "result_json" in insert_sql
    assert result["status"] == "todo"
    assert fake_radar.analyses["ai cake"]["status"] == "completed"
    assert fake_radar.analyses["ai cake"]["prompt_version"] == "v3"


def test_mark_analysis_failed_updates_d1(fake_radar):
    fake_radar.add_term("AI Cake")
    fake_radar.set_analysis("AI Cake", status="running", result_json="draft")
    d1.mark_analysis_failed("AI Cake", "network error")
    sql, params = fake_radar.executes[-1]
    assert "UPDATE radar_term_analyses" in sql
    assert params[0] == "network error"
    assert fake_radar.analyses["ai cake"]["status"] == "failed"


def test_ai_verdict_preserves_manual_rejection_and_status(fake_radar):
    fake_radar.add_term("manual rejection")
    fake_radar.set_status(
        "manual rejection", status="parked", is_favorite=0,
        rejected_at="2026-11-28T00:00:00Z",
        rejected_reason="manual decision", rejected_source="manual",
    )

    d1.write_result("manual rejection", "analysis", [], "做")

    status = fake_radar.statuses["manual rejection"]
    assert status["status"] == "parked"
    assert status["is_favorite"] == 0
    assert status["rejected_source"] == "manual"
    assert status["rejected_reason"] == "manual decision"


def test_ai_rejection_preserves_manual_favorite_state(fake_radar):
    fake_radar.add_term("manual favorite")
    fake_radar.set_status(
        "manual favorite", status="todo", is_favorite=1,
        rejected_at="2026-11-28T00:00:00Z",
        rejected_reason="manual decision", rejected_source="manual",
    )

    d1.write_result("manual favorite", "analysis", [], "不做", reason="AI decision")

    status = fake_radar.statuses["manual favorite"]
    assert status["status"] == "todo"
    assert status["is_favorite"] == 1
    assert status["rejected_source"] == "manual"
    assert status["rejected_reason"] == "manual decision"


def test_ai_verdict_does_not_downgrade_workflow_state(fake_radar):
    fake_radar.add_term("already live")
    fake_radar.set_status("already live", status="live", is_favorite=1)

    d1.write_result("already live", "analysis", [], "做")

    status = fake_radar.statuses["already live"]
    assert status["status"] == "live"
    assert status["is_favorite"] == 1

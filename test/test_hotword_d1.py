# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

"""Radar D1 adapter tests: analysis writes, prompt versions, and todo reads."""

from src.app.tools.adapters.hotwords import d1


class FakeRadarDB:
    def __init__(self):
        self.queries = []
        self.executes = []
        self.analysis = {"ai cake": "1) Intent\nSalary calculator tool."}
        self.todo = [
            {"term_id": 1, "term_key": "ai cake", "term": "AI Cake",
             "status": "todo", "updated_at": "2026-11-28T10:00:00.000Z"}
        ]

    def query(self, sql, params=None):
        params = params or []
        self.queries.append((sql, params))
        if "SELECT a.result_json" in sql:
            text = self.analysis.get(params[0], "")
            return [{"result_json": text}] if text else []
        if "FROM radar_term_status s" in sql and "s.status = 'todo'" in sql:
            return list(self.todo[:params[0]])
        if "SELECT COUNT(*) AS n" in sql and "FROM radar_term_status" in sql:
            return [{"n": len(self.todo)}]
        if "SELECT COUNT(*) AS n" in sql and "FROM radar_terms" in sql:
            return [{"n": 1}]
        if "SELECT COUNT(*) AS n" in sql and "FROM radar_candidates" in sql:
            return [{"n": 1}]
        if "FROM radar_runs ORDER BY" in sql:
            return []
        return []

    def execute(self, sql, params=None):
        self.executes.append((sql, params or []))


def test_analysis_text_reads_radar_term_analyses(monkeypatch):
    db = FakeRadarDB()
    monkeypatch.setattr(d1, "radar_database", db)

    assert d1.analysis_text("  AI   Cake ") == "1) Intent\nSalary calculator tool."
    assert d1.analysis_text("unknown") == ""
    assert "JOIN radar_terms t ON t.term_id = a.term_id" in db.queries[0][0]


def test_todo_queue_reads_term_status_not_kv(monkeypatch):
    db = FakeRadarDB()
    monkeypatch.setattr(d1, "radar_database", db)

    rows = d1.todo_rows()
    assert rows[0]["term"] == "AI Cake"
    assert d1.todo_count() == 1
    sql = db.queries[0][0]
    assert "s.is_favorite = 1" in sql
    assert "s.rejected_at IS NULL" in sql
    assert "ORDER BY s.updated_at ASC" in sql


def test_candidate_snapshot_and_meta_exclude_curated_terms(monkeypatch):
    db = FakeRadarDB()
    db.add_term("AI Cake")
    db.add_candidate("AI Cake")
    db.runs = [{"run_id": "run-1", "status": "completed",
                "started_at": "2026-11-28T00:00:00.000Z",
                "finished_at": "2026-11-28T00:01:00.000Z",
                "geo_count": 1, "term_count": 1, "metadata_json": "{}"}]
    monkeypatch.setattr(d1, "radar_database", db)

    before = d1.snapshot(status="doing")
    assert len(before["items"]) == 1
    assert before["meta"]["candidateCount"] == 1

    db.set_status("AI Cake", status="todo", is_favorite=1)
    after = d1.snapshot(status="doing")
    assert after["items"] == []
    assert after["meta"]["candidateCount"] == 0
    meta_sql = next(sql for sql, _ in db.queries if "FROM radar_candidates c" in sql)
    assert "COALESCE(s.status, 'new') = 'new'" in meta_sql
    assert "s.rejected_at IS NULL" in meta_sql


def test_write_result_persists_prompt_version_and_analysis(monkeypatch):
    db = FakeRadarDB()
    monkeypatch.setattr(d1, "radar_database", db)

    result = d1.write_result(
        "AI Cake", "Complete analysis body", ["工具查询"],
        "做", reason="", model="gpt-test", prompt_version="v3",
    )

    insert_sql, insert_params = db.executes[0]
    assert "prompt_version" in insert_sql
    assert insert_params[4] == "v3"
    assert "result_json" in insert_sql
    assert result["status"] == "todo"
    assert db.executes[-1][0].startswith("UPDATE radar_term_analyses")
    assert db.executes[-1][1][0]


def test_mark_analysis_failed_updates_d1(monkeypatch):
    db = FakeRadarDB()
    monkeypatch.setattr(d1, "radar_database", db)

    d1.mark_analysis_failed("AI Cake", "network error")

    sql, params = db.executes[-1]
    assert "UPDATE radar_term_analyses" in sql
    assert params[0] == "network error"

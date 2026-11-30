from src.app.tools import metrics_tools


def test_click_stats_reads_analytics_database(monkeypatch):
    calls = []
    rows = [{"site": "music", "event": "page_view", "cnt": 12}]

    class AnalyticsDatabase:
        def query(self, sql, params):
            calls.append((sql, params))
            return rows

    monkeypatch.setattr(metrics_tools, "analytics_database", AnalyticsDatabase())

    result = metrics_tools.MetricsOps().click_stats(days=1)

    assert len(calls) == 1
    assert "FROM events" in calls[0][0]
    assert result["total_events"] == 12
    assert result["by_site"] == {"music": {"page_view": 12}}


def test_click_stats_propagates_analytics_database_errors(monkeypatch):
    class AnalyticsDatabase:
        def query(self, sql, params):
            raise RuntimeError("analytics D1 unavailable")

    monkeypatch.setattr(metrics_tools, "analytics_database", AnalyticsDatabase())

    try:
        metrics_tools.MetricsOps().click_stats()
    except RuntimeError as exc:
        assert str(exc) == "analytics D1 unavailable"
    else:
        raise AssertionError("analytics database errors must not be hidden")

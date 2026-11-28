# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""LangSmith 层级与工具可见性回归（声明式切面 + LangGraph 子图版）。

trace 由两层拼出来：LangGraph 自己为每个节点（含逐词子图里的步骤节点）建 run，
`observability.observed` 切面为根与工具建 span，父子都靠 contextvar 自动继承：
    外层 root → 热词 run → LangGraph → fetch_one / analyze_word
                                        └─ 子图：gather_serp → gather_trend → llm_analyze
                                                    → write_result → collect_word
本文件验证三件事：
  ① 一条树：6 个词展开在同一条 trace 下，不散成独立根；LLM 挂在对应词的 llm_analyze 下；
  ② 可观测：热词线与常规线共用 registry 的统一 tool span（tool:fetch_serp /
     tool:fetch_trend / tool:write_hotword_result / tool:next_candidate …），且各自嵌在
     调用它的那个步骤节点下；出入参是真实 ToolOutput；源挂了 span 标红且 retryable=True，
     业务照常降级，被跳过的取数不伪造 span（该步的词结果里留下 notice 与 evidence=False）；
  ③ 零开销：关追踪时不建 span、不注入回链字段、不 import SDK 运行时。

父子断言用「后代关系」而不是「直接 parent」——LangGraph 会自动插入图/节点层，
切面不该假设中间没有这些层；重要的是整棵树连通、叶子挂在正确的步骤下。
"""

from __future__ import annotations

import json

import pytest
from langsmith import client as ls_client, run_helpers, schemas as ls_schemas
from langsmith import trace as ls_trace, traceable, utils
from langsmith.run_trees import RunTree

from src.app.config import settings
from src.app.enums import TraceName
from src.app.tools.adapters.hotwords import d1
from src.app.tools.adapters.hotwords import fetch
from src.app.tools.adapters.hotwords import scrape_serp, scrape_trend
from src.app.tools.adapters.hotwords import wordlib
from src.app.utils import llm_io
from src.app.utils.source_errors import SourceUnavailable
from src.app.graph import hotword_graph
from src.app.tools.registry import tool_registry


@pytest.fixture
def traced_runs(monkeypatch):
    """打开追踪但不出网：post 收集 RunTree，patch 空转。"""
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_fake")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_pt_fake")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "http://127.0.0.1:9")
    utils.get_env_var.cache_clear()
    monkeypatch.setattr(utils, "tracing_is_enabled", lambda ctx=None: True)
    monkeypatch.setattr(ls_client.Client, "info",
                        property(lambda self: ls_schemas.LangSmithInfo()))
    runs: list[RunTree] = []
    monkeypatch.setattr(RunTree, "post", lambda self: runs.append(self))
    monkeypatch.setattr(RunTree, "patch", lambda self: None)
    yield runs
    utils.get_env_var.cache_clear()


def _seed(fake_radar, monkeypatch, count=6, llm=None):
    """离线铺候选词：SERP / Trends / LLM 全部替身，不碰任何外部服务。"""
    monkeypatch.setattr(fetch, "SERP_GAP_SEC", 0)
    for i in range(count):
        fake_radar.add_term(f"term {i}")
        fake_radar.add_candidate(f"term {i}")
    monkeypatch.setattr(scrape_serp, "fetch_serp",
                        lambda term, session=None, limit=10: {
                            "engine": "duckduckgo", "items": [], "attempts": []})
    monkeypatch.setattr(scrape_trend, "fetch_interest",
                        lambda term, session=None, geo="": {
                            "points": [{"d": "2026-01-01", "v": 50}],
                            "summary": {"avg": 50}, "attempts": []})
    monkeypatch.setattr(llm_io, "complete", llm or (lambda messages, **_: (
        "7) 结论：观望，等长尾\n8) 信号标签：工具查询", "fake")))


@traceable(run_type="llm", name="ChatOpenAI")
def _fake_openai_call(term: str) -> dict:
    """模拟 wrap_openai 装饰过的 create：验证它把父 run 认成词 span。"""
    return {"choices": [{"message": {"content": "ok"}}]}


def _under(runs: list[RunTree], run: RunTree, ancestor_id: str) -> bool:
    """run 是否是 ancestor_id 的后代（含直接子节点）；切面不假设中间层数。"""
    by_id = {str(r.id): r for r in runs}
    cur = run
    seen: set[str] = set()
    while cur is not None and str(cur.id) not in seen:
        pid = str(cur.parent_run_id) if cur.parent_run_id else ""
        if pid == ancestor_id:
            return True
        seen.add(str(cur.id))
        cur = by_id.get(pid)
    return False


def _named(runs: list[RunTree], node: str) -> list[RunTree]:
    """按节点名取 LangGraph 自己建的 run——步骤节点名只出现在逐词子图那一层。"""
    return [r for r in runs if r.name == node]


def _word(run: RunTree) -> dict:
    """从步骤节点的 run 里取出它处理的那个词的结果（state 通道 word）。"""
    outputs = run.outputs or {}
    return outputs.get("word") or {}


def test_batch_tree_is_nested_under_graph_root(fake_radar, monkeypatch, traced_runs):
    """一条根展开看完 6 个词：run 挂外层根、每词一条 collect_word 在 run 下、LLM 在对应词的 llm_analyze 下。"""
    seen_in_llm: list[tuple[str, str]] = []

    def llm(messages, **_):
        current = run_helpers.get_current_run_tree()
        seen_in_llm.append((current.name, str(current.id)) if current else ("", ""))
        term = messages[-1]["content"].split("关键词：")[1].split("\n")[0]
        _fake_openai_call(term)
        return "7) 结论：观望，等长尾\n8) 信号标签：工具查询", "fake"

    _seed(fake_radar, monkeypatch, count=6, llm=llm)

    with ls_trace("site-agent:analyze_hotwords") as root:
        out = hotword_graph.run_hotwords(limit=6)

    run = next(r for r in traced_runs if r.name == TraceName.HOTWORD_RUN)
    words = _named(traced_runs, "collect_word")
    analyzes = _named(traced_runs, "llm_analyze")
    llms = [r for r in traced_runs if r.name == "ChatOpenAI"]

    assert str(run.parent_run_id) == str(root.id)   # 根切面挂外层 root
    assert len(words) == 6 and len(llms) == 6
    assert all(_under(traced_runs, w, str(run.id)) for w in words)
    # 每个 LLM run 挂在本词的 llm_analyze 节点下（contextvar 自动继承），不是散落的根
    assert all(any(_under(traced_runs, r, str(a.id)) for a in analyzes) for r in llms)
    assert len(seen_in_llm) == 6
    assert all(name == "llm_analyze" for name, _ in seen_in_llm)
    # 每个词的判定 run 都是独立 run，没有互相串
    assert len({wid for _, wid in seen_in_llm}) == 6

    assert out["analyzed"] == 6
    assert out["traceRun"]["runId"].startswith("hotwords-")
    assert out["traceRun"]["traceRunId"] == str(run.id)
    assert out["traceRun"]["traceId"] == str(root.id)
    # 主线程 contextvar 在切面退出后干净归位
    assert run_helpers.get_current_run_tree() is None


def test_word_failure_is_recorded_without_breaking_others(fake_radar, monkeypatch,
                                                          traced_runs):
    """某词 LLM 抛异常：该词的 llm_analyze run 里带真因，其余词照常完成且在同一棵树下。"""
    def llm(messages, **_):
        term = messages[-1]["content"].split("关键词：")[1].split("\n")[0]
        if term.endswith("2"):
            raise RuntimeError("LLM 连接超时")
        return "7) 结论：观望，等长尾\n8) 信号标签：工具查询", "fake"

    _seed(fake_radar, monkeypatch, count=5, llm=llm)

    with ls_trace("site-agent:analyze_hotwords") as root:
        out = hotword_graph.run_hotwords(limit=5)

    run = next(r for r in traced_runs if r.name == TraceName.HOTWORD_RUN)
    analyzes = _named(traced_runs, "llm_analyze")
    assert str(run.parent_run_id) == str(root.id)
    assert len(analyzes) == 5
    assert all(_under(traced_runs, a, str(run.id)) for a in analyzes)
    # 节点不抛异常，失败写在 state 的 word.error 上——所以可见性靠节点 run 的产出
    failed = [a for a in analyzes if "LLM 连接超时" in str(_word(a).get("error"))]
    assert len(failed) == 1
    assert out["analyzed"] == 4 and out["failed"] == 1
    assert run.outputs["analyzed"] == 4


def test_batch_nests_under_real_langgraph_node(fake_radar, monkeypatch, traced_runs):
    """真实 LangGraph 节点里调用（不是手工造的根）：run span 要挂在节点 run 下。"""
    from typing import TypedDict

    from langchain_core.runnables.config import var_child_runnable_config
    from langchain_core.tracers.langchain import LangChainTracer
    from langgraph.graph import END, START, StateGraph

    monkeypatch.setattr(LangChainTracer, "_persist_run_single", lambda self, run: None)
    _seed(fake_radar, monkeypatch, count=3)

    node_run_ids: list[str] = []

    class S(TypedDict):
        out: dict

    def node(state: S) -> dict:
        current = run_helpers.get_current_run_tree()
        node_run_ids.append(str(current.id) if current else "")
        # langgraph 0.3.x 对「被当作节点调用的图」强制 values 模式（Pregel._defaults），
        # 而两条线都是独立根图、共用驱动器按 updates 取增量。这里只清掉继承来的 pregel
        # 任务配置，LangSmith 的 run tree 上下文保留——本用例验的就是 span 父子关系。
        token = var_child_runnable_config.set(None)
        try:
            return {"out": hotword_graph.run_hotwords(limit=3)}
        finally:
            var_child_runnable_config.reset(token)

    graph = (StateGraph(S).add_node("analyze", node)
             .add_edge(START, "analyze").add_edge("analyze", END).compile())
    result = graph.invoke({"out": {}},
                          config={"run_name": "site-agent:analyze_hotwords"})

    run = next(r for r in traced_runs if r.name == TraceName.HOTWORD_RUN)
    tools = [r for r in traced_runs if r.run_type == "tool"]
    assert node_run_ids and node_run_ids[0]
    assert str(run.parent_run_id) == node_run_ids[0]
    # 中间节点 run 被本用例 stub 掉持久化，traced_runs 里没有它们，
    # 无法沿 parent 链回溯；只断言工具 span 都认得到一个父（完整层级由首个用例验）。
    assert len(tools) == 13 and all(str(t.parent_run_id) for t in tools)
    assert result["out"]["analyzed"] == 3


def test_early_return_still_has_batch_span_and_link(monkeypatch, traced_runs):
    """D1 读取失败提前返回：run span 照样记录 error，返回照样带根 run 回链。"""
    class BoomD1:
        def query(self, *a, **k):
            raise RuntimeError("D1 unreachable")

    monkeypatch.setattr(d1, "radar_database", BoomD1())
    with ls_trace("site-agent:analyze_hotwords") as root:
        out = hotword_graph.run_hotwords(limit=5)

    run = next(r for r in traced_runs if r.name == TraceName.HOTWORD_RUN)
    assert str(run.parent_run_id) == str(root.id)
    assert "候选查询失败" in out["error"]
    assert out["traceRun"]["traceRunId"] == str(run.id)
    assert run.outputs["error"].startswith("候选查询失败")


def test_tracing_off_has_no_spans_and_plain_result(fake_radar, monkeypatch):
    """关闭追踪时零开销：正常出结果，不生成 traceRun，也不 import langsmith 运行时。"""
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setattr(settings, "langsmith_api_key", "")
    _seed(fake_radar, monkeypatch, count=3)

    out = hotword_graph.run_hotwords(limit=3)
    assert out["analyzed"] == 3
    assert "traceRun" not in out
    assert run_helpers.get_current_run_tree() is None


# ---------------------------------------------------------------------------
# 工具可见性：热词线与常规线共用 registry 的 30 个 RuntimeTool，都要看得到出入参
# ---------------------------------------------------------------------------
def test_run_tool_spans_capture_serp_trend_writes(fake_radar, monkeypatch, traced_runs):
    """每词三条 tool span + 每轮一次取词 + 判例读一次，各自嵌在调用它的步骤节点下。"""
    def llm(messages, **_):
        _fake_openai_call("x")
        return "7) 结论：不做，影视作品\n8) 信号标签：工具查询", "fake"

    _seed(fake_radar, monkeypatch, count=3, llm=llm)
    with ls_trace("site-agent:analyze_hotwords") as root:
        out = hotword_graph.run_hotwords(limit=3)

    run = next(r for r in traced_runs if r.name == TraceName.HOTWORD_RUN)
    tools = [r for r in traced_runs if r.run_type == "tool"]
    assert str(run.parent_run_id) == str(root.id)
    assert len(_named(traced_runs, "collect_word")) == 3
    # 3 词 × (fetch_serp/fetch_trend/write_hotword_result) + 3 次取词（达 limit 即停）+ 1 条判例读
    assert len(tools) == 13

    readers = [r for r in tools if r.name == "tool:next_candidate"]
    assert len(readers) == 3 and all(_under(traced_runs, r, str(run.id)) for r in readers)
    assert readers[0].inputs["seen"] == []
    assert readers[0].outputs["ok"] is True
    assert readers[0].outputs["result"]["term"] == "term 0"
    assert readers[-1].outputs["result"]["term"] == "term 2"

    ex_readers = [r for r in tools if r.name == "tool:read_examples"]
    assert len(ex_readers) == 1 and _under(traced_runs, ex_readers[0], str(run.id))
    assert ex_readers[0].outputs["ok"] is True

    # ★工具挂在哪一步下面，由「哪个节点调它」决定——连线即层级，测试把这条不变量钉住
    for tool_name, node_name in (("tool:next_candidate", "fetch_one"),
                                 ("tool:fetch_serp", "gather_serp"),
                                 ("tool:fetch_trend", "gather_trend"),
                                 ("tool:write_hotword_result", "write_result")):
        hosts = _named(traced_runs, node_name)
        spans = [r for r in tools if r.name == tool_name]
        assert len(spans) == len(hosts) == 3, (tool_name, node_name)
        assert all(any(_under(traced_runs, s, str(h.id)) for h in hosts) for s in spans)

    serp = next(r for r in tools if r.name == "tool:fetch_serp")
    assert serp.inputs == {"term": "term 0"}
    assert serp.outputs["ok"] is True
    body = serp.outputs["result"]
    assert body["fromCache"] is False
    assert "itemCount" in body and "competition" in body
    assert body["writes"][0]["kind"] == "serp_json"
    assert all(w["ok"] for w in body["writes"])
    # 适配器 note 的诊断属于这次工具调用，不漂到外层步骤节点 run
    assert serp.outputs["engine"] == "duckduckgo"

    trend = next(r for r in tools if r.name == "tool:fetch_trend")
    assert trend.inputs == {"term": "term 0"}
    tbody = trend.outputs["result"]
    assert tbody["ok"] is True and "pointCount" in tbody and tbody["writes"]
    assert trend.outputs["pointCount"] == 1

    kvwrite = next(r for r in tools if r.name == "tool:write_hotword_result")
    assert kvwrite.inputs["verdict"] == "不做"
    assert kvwrite.inputs["item"]["term"] == "term 0"
    wbody = kvwrite.outputs["result"]
    assert wbody["textChars"] > 0 and wbody["textPreview"]
    assert wbody["status"] == "rejected"
    assert {w["kind"] for w in wbody["writes"]} == {
        "radar_term_analyses", "radar_term_status"}
    assert wbody["writeErrors"] == []

    llms = [r for r in traced_runs if r.name == "ChatOpenAI"]
    assert len(llms) == 3
    assert all(any(_under(traced_runs, r, str(a.id))
                   for a in _named(traced_runs, "llm_analyze")) for r in llms)
    assert out["analyzed"] == 3


def test_source_down_marks_tool_spans_red_and_batch_continues(fake_radar, monkeypatch,
                                                             traced_runs):
    """源整体挂掉：只撞一次，span 标红带真因且 retryable=True；后续词跳过取数
    （没有工具调用就不伪造 span，词结果里留 notice + evidence=False），整轮不中止。"""
    _seed(fake_radar, monkeypatch, count=8)

    def serp_boom(term, session=None, limit=10):
        raise SourceUnavailable("duckduckgo", "连不上 DuckDuckGo 出口", [])

    def trend_boom(term, session=None, geo=""):
        raise SourceUnavailable("google-trends", "Google Trends 连接超时", [])

    monkeypatch.setattr(scrape_serp, "fetch_serp", serp_boom)
    monkeypatch.setattr(scrape_trend, "fetch_interest", trend_boom)

    with ls_trace("site-agent:analyze_hotwords"):
        out = hotword_graph.run_hotwords(limit=8)

    serp_spans = [r for r in traced_runs if r.name == "tool:fetch_serp"]
    trend_spans = [r for r in traced_runs if r.name == "tool:fetch_trend"]
    assert len(serp_spans) == 1 and len(trend_spans) == 1
    assert "连不上 DuckDuckGo 出口" in serp_spans[0].error
    assert "Google Trends 连接超时" in trend_spans[0].error
    assert serp_spans[0].outputs["ok"] is False
    assert serp_spans[0].outputs["retryable"] is True
    assert trend_spans[0].outputs["retryable"] is True

    assert len(_named(traced_runs, "collect_word")) == 8
    # 跳过的 7 词没有工具 span，但 gather_serp 节点的产出里带着那条 notice
    serp_nodes = _named(traced_runs, "gather_serp")
    assert len(serp_nodes) == 8
    assert sum("本轮已跳过" in str(n.outputs) for n in serp_nodes) == 7

    assert out["disabledSources"] == ["serp", "trend"]   # 只给名字，人读名是前端的事
    assert sum("SERP 未取到" in (r.get("notice") or "") for r in out["items"]) == 8
    assert all(r["evidence"] == {"serp": False, "trend": False} for r in out["items"])
    assert out["analyzed"] == 8 and out["failed"] == 0


def test_d1_write_failure_is_visible_on_tool_span(fake_radar, monkeypatch, traced_runs):
    """正文写失败：tool:write_hotword_result 直接显示 D1 错误，人工状态不写。"""
    _seed(fake_radar, monkeypatch, count=1)
    original_execute = fake_radar.execute
    def fail_analysis(sql, params=None):
        if "INSERT INTO radar_term_analyses" in sql and "result_json" in sql:
            raise RuntimeError("D1 write failed")
        return original_execute(sql, params)
    monkeypatch.setattr(fake_radar, "execute", fail_analysis)

    with ls_trace("site-agent:analyze_hotwords"):
        out = hotword_graph.run_hotwords(limit=1)

    span = next(r for r in traced_runs if r.name == "tool:write_hotword_result")
    body = span.outputs["result"]
    assert body["stoppedAfterTextFailure"] is False
    assert body["writeErrors"] == ["D1 write failed"]
    assert out["failed"] == 1 and out["items"][0]["writeErrors"] == ["D1 write failed"]
    assert fake_radar.statuses == {}


def test_runtime_tools_emit_tool_spans_with_io(fake, fake_radar, traced_runs):
    """30 个 RuntimeTool 统一打点：成功带返回体，Input 校验失败要让 span 标红。"""
    for i in range(2):
        fake_radar.add_term(f"term {i}")
        fake_radar.add_candidate(f"term {i}")
    ok = tool_registry.run("get_hotwords", limit=5)
    bad = tool_registry.run("get_flag")       # key 必填，故意不传

    good_span = next(r for r in traced_runs if r.name == "tool:get_hotwords")
    bad_span = next(r for r in traced_runs if r.name == "tool:get_flag")
    assert good_span.run_type == "tool" and bad_span.run_type == "tool"
    assert good_span.inputs == {"limit": 5}
    json.dumps(good_span.inputs, ensure_ascii=False)   # 上报前必须可序列化
    assert good_span.outputs["ok"] is True
    assert len(good_span.outputs["result"]["items"]) == 2
    assert good_span.extra["metadata"]["kind"] == "read"
    assert good_span.error in (None, "")

    assert ok["ok"] is True and bad["ok"] is False
    assert bad_span.outputs["ok"] is False
    assert bad_span.error and "key" in bad_span.error.lower()


def test_runtime_tool_span_nests_under_real_langgraph_node(fake, monkeypatch, traced_runs):
    """真实 graph 节点里调工具：tool:* span 挂在节点下，不是又一条孤立根。"""
    from typing import TypedDict

    from langchain_core.tracers.langchain import LangChainTracer
    from langgraph.graph import END, START, StateGraph

    monkeypatch.setattr(LangChainTracer, "_persist_run_single", lambda self, run: None)
    node_run_ids: list[str] = []

    class S(TypedDict):
        out: dict

    def node(state: S) -> dict:
        current = run_helpers.get_current_run_tree()
        node_run_ids.append(str(current.id) if current else "")
        return {"out": tool_registry.run("get_hotwords", limit=2)}

    graph = (StateGraph(S).add_node("tools", node)
             .add_edge(START, "tools").add_edge("tools", END).compile())
    result = graph.invoke({"out": {}}, config={"run_name": "site-agent:word_plan_page"})

    span = next(r for r in traced_runs if r.name == "tool:get_hotwords")
    assert node_run_ids and node_run_ids[0]
    assert str(span.parent_run_id) == node_run_ids[0]
    assert span.outputs["ok"] is True
    assert result["out"]["ok"] is True


def test_compact_io_and_trace_tool_zero_overhead(monkeypatch):
    """出入参清洗保留结构、截断长值；关闭追踪时 trace_tool 就是原函数调用。"""
    from src.app.observability import langsmith as ls
    from src.app.observability.langsmith import MAX_IO_CHARS, compact_io, trace_tool

    out = compact_io({"term": "x" * (MAX_IO_CHARS + 500),
                      "items": list(range(200)), "nested": {"ok": True}})
    assert out["term"].endswith("已截断]")
    assert len(out["items"]) == 61            # 60 项 + 1 条数量提示
    assert out["nested"]["ok"] is True

    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setattr(settings, "langsmith_api_key", "")

    def must_not_run(*args, **kwargs):
        raise AssertionError("关闭追踪时不该做出入参清洗")

    # _compact_envelope 只在追踪开启分支里跑；关掉后 trace_tool 必须直接调用 func
    monkeypatch.setattr(ls, "_compact_envelope", must_not_run)
    assert trace_tool(lambda: 42, name="tool:x", inputs={"a": 1}) == 42

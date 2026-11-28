# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""热词分析判据、提示词和 Radar D1 写回链路测试。"""

import pytest

from src.app.enums import HotwordStep, Intent
from src.app.prompts import hotword_messages as hm
from src.app.tools.adapters.hotwords import d1, fetch, wordlib
from src.app.tools.adapters.hotwords import scrape_serp, scrape_trend
from src.app.utils import llm_io
from src.app.graph import hotword_graph
from src.app.graph.hotword_graph import resolve_steps
from src.app.nodes.hotword_llm_node import decide, redline_of, signals_of, verdict_of
from src.app.nodes.hotword_serp_node import serp_brief, work_signal
from src.app.services.tool_service import INTENT_TOOLS, STEP_TOOLS
from src.app.tools.registry import tool_registry


def test_build_messages_keeps_serp_titles():
    msgs = hm.build_messages({
        "term": "nayyi naveli",
        "related": ["a", "b", "c", "d", "e", "f", "g"],
        "hints": ["工具查询"],
        "geoCount": 3, "traffic": 900,
        "serp": [{"domain": "imdb.com", "title": "Nayyi Naveli (2026 film)"},
                 {"domain": "en.wikipedia.org", "title": "Nayyi Naveli"}],
    })
    assert len(msgs) == 2 and msgs[0]["role"] == "system"
    assert "8) 信号标签" in msgs[0]["content"]
    user = msgs[1]["content"]
    assert "Nayyi Naveli (2026 film)" in user    # 辨形全靠标题
    assert "关联查询：a / b / c / d / e / f\n" in user   # 关联词最多 6 条
    assert " / g" not in user
    assert "命中的常青信号：工具查询" in user
    assert "覆盖地区数：3 个" in user


def test_build_messages_without_serp():
    user = hm.build_messages({"term": "x", "related": [], "hints": []})[1]["content"]
    assert "关联查询：（无）" in user
    assert "现有搜索结果" not in user
    assert "未命中明显常青信号" in user


def test_pick_examples_only_manual_with_generic_reason():
    """判例只取人工标记 + 有泛化价值理由；排除 AI 判定、占位理由、纯释义。"""
    rows = [
        {"term": "how to sound better", "reason": "改写润色，要的是一次性答案", "source": "manual", "updatedAt": 500},
        {"term": "doomsday", "reason": "世界末日", "source": "manual", "updatedAt": 490},       # 纯释义<4字? 4字，但无模式——靠去重/长度
        {"term": "some ai term", "reason": "AI 判定不做", "source": "ai", "updatedAt": 480},   # AI 判定排除
        {"term": "foo", "reason": "搜索意图不是找工具，做站没流量", "source": "manual", "updatedAt": 470},  # 已固化，跳过
        {"term": "bar", "reason": "热度下降", "source": "manual", "updatedAt": 460},            # 已固化，跳过
        {"term": "", "reason": "有理由但没词", "source": "manual", "updatedAt": 455},
        {"term": "baz", "reason": "", "source": "manual", "updatedAt": 450},
        {"term": "欧盟新规什么时候生效", "reason": "查的是当期政策资讯，内容很快过时", "source": "manual", "updatedAt": 440},
    ]
    ex = wordlib.pick_examples(rows)
    terms = [e["term"] for e in ex]
    assert "how to sound better" in terms
    assert "欧盟新规什么时候生效" in terms
    assert "some ai term" not in terms           # AI 判定不学习
    assert "foo" not in terms and "bar" not in terms  # 已固化理由不重复注入
    assert "baz" not in terms and "" not in terms


def test_pick_examples_dedup_by_reason_and_limit():
    """同一理由只留最新一条；limit 生效；上限 20 封顶。"""
    rows = [
        {"term": f"old-{i}", "reason": "查的是一次性资讯不是工具", "source": "manual", "updatedAt": 100 + i}
        for i in range(5)
    ] + [
        {"term": f"uniq-{i}", "reason": f"第{i}种独立理由说明", "source": "manual", "updatedAt": 200 + i}
        for i in range(10)
    ]
    # 取足够多时验证「同理由只留一条」：5 条 old 同理由 → 只剩 1 条
    all_ex = wordlib.pick_examples(rows, limit=99)
    assert sum(1 for e in all_ex if e["term"].startswith("old-")) == 1
    assert sum(1 for e in all_ex if e["term"].startswith("uniq-")) == 10
    # limit 生效
    assert len(wordlib.pick_examples(rows, limit=3)) == 3
    assert len(all_ex) <= 20


def test_pick_examples_handles_bad_input():
    assert wordlib.pick_examples(None) == []
    assert wordlib.pick_examples("not a list") == []
    assert wordlib.pick_examples([None, 3, "x"]) == []


def test_examples_line_format():
    assert hm.examples_line([]) == ""
    line = hm.examples_line([{"term": "abc", "reason": "理由一"}])
    assert "过去判定「不做」" in line and "abc — 理由一" in line


def test_verdict_of():
    assert verdict_of("1) 词义…\n7) 结论：做，理由") == "做"
    assert verdict_of("7) 结论: 观望，等长尾") == "观望"
    assert verdict_of("8) 结论：不做，人名") == "不做"
    assert verdict_of("结论：观望但明显不做") == "不做"   # 小节号变了也能兜住
    assert verdict_of("没有结论小节") == ""


def test_redline_of():
    assert "姓名权" in redline_of("这是真人姓名，有侵权风险")
    assert "版权" in redline_of("这是一部电影，涉版权")
    assert redline_of("看着像电影但其实不是") == ""       # 不能误杀


def test_work_signal_needs_two_hits():
    two = [{"title": "Foo (2026 film)", "domain": "imdb.com"},
           {"title": "Foo box office", "domain": " variety.com"}]
    assert "具体作品" in work_signal(two)
    assert work_signal(two[:1]) == ""
    assert work_signal([]) == ""


def test_signals_of():
    assert signals_of("8) 信号标签：工具查询、日程日期") == ["工具查询", "日程日期"]
    assert signals_of("8) 信号标签：无") == []
    assert signals_of("没有第 8 节") is None
    assert len(signals_of("8) 信号标签：工具查询、价格规格、日程日期、资格政策")) == 3


def test_decide_priority():
    assert decide("7) 结论：做，工具站") == ("做", "")
    assert decide("7) 结论：观望") == ("观望", "")
    assert decide("7) 结论：不做") == ("不做", "")
    verdict, reason = decide("7) 结论：观望，但是真人姓名有侵权风险")
    assert verdict == "不做" and "姓名权" in reason
    verdict, reason = decide(
        "7) 结论：做",
        "SERP 标题显示这是具体作品（Foo (2026 film)）")
    assert verdict == "不做" and "具体作品" in reason


def test_serp_brief_fallback_to_domains():
    assert serp_brief({"items": [{"domain": "a.com", "title": "A"}]}) == [
        {"domain": "a.com", "title": "A"}]
    assert serp_brief({"competition": {"domains": ["b.com"]}}) == [
        {"domain": "b.com", "title": ""}]
    assert serp_brief(None) == []


def test_analyze_hotwords_is_a_line_not_a_tool():
    """两条线都是编排：编排本身不进 registry，编排调用的 IO 才是工具。

    2026-11-20 分层归位：analyze_hotwords 从 tools 移除，由独立的 `POST /hotwords`
    触发 graph 的 run_hotwords；热词线的逐词 IO 与常规线一样按名字表经 tool_service
    分发到 registry（execute_for_intent / execute_for_step）。
    """
    assert "analyze_hotwords" not in tool_registry.names()
    assert "analyze_hotwords" not in INTENT_TOOLS
    assert "get_hotwords" in INTENT_TOOLS[Intent.WORD_PLAN_PAGE.value]
    assert set(STEP_TOOLS) == {s.value for s in HotwordStep}   # 步骤名口径唯一
    for step, name in STEP_TOOLS.items():
        assert name in tool_registry.names(), f"步骤 {step} 路由到不存在的工具 {name}"



# ---- 2026-11-13：DeepSeek 上线后的三处修复（防止悄悄退化） ----

def test_llm_uses_shared_client_and_normalizes_dict(monkeypatch, caplog):
    """逐词 LLM 必须走 get_llm()（含 trace/HTTP 钩子），且能归一 wrap_openai 的 dict 形态。

    此前裸建 OpenAI 客户端 + 裸写 resp.choices[0].message.content，既不进 trace，
    遇到 dict 响应会直接抛 AttributeError 把整条算成失败。
    """
    import logging
    import src.app.llm.provider as provider

    calls = {}

    def fake_create(**kwargs):
        calls.update(kwargs)
        return {"choices": [{"message": {"role": "assistant", "content": "7) 结论：观望"},
                             "finish_reason": "stop"}]}

    class FakeCompletions:
        create = staticmethod(fake_create)

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    # llm_io 读的是 config 模块属性，patch src.app.config 才生效
    monkeypatch.setattr(provider, "get_llm", lambda: FakeClient())
    monkeypatch.setattr("src.app.config.LLM_API_KEY", "sk-test")
    monkeypatch.setattr("src.app.config.LLM_MODEL", "deepseek-flash")
    monkeypatch.setattr("src.app.config.LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr("src.app.config.LLM_THINKING", "auto")

    with caplog.at_level(logging.WARNING):
        text, model = llm_io.complete([{"role": "user", "content": "x"}], max_tokens=hm.MAX_TOKENS)

    assert text == "7) 结论：观望"
    assert model == "deepseek-flash"
    assert calls["max_tokens"] == hm.MAX_TOKENS == 2000  # 不再被推理 token 吃光预算
    assert calls["temperature"] == 0 and calls["timeout"] == 60
    # DeepSeek 思考模式默认开，逐词分析必须显式关掉，否则 2000 全被 reasoning 吃掉
    assert calls["extra_body"] == {"thinking": {"type": "disabled"}}


def test_llm_empty_content_reports_real_cause(monkeypatch, caplog):
    """线上真实响应：finish_reason=length、content=""、reasoning_tokens=2000。

    此前逐词分析一律报「LLM_API_KEY 未配置或返回为空」，与现场对不上。
    现在必须指向「输出预算耗尽」，并带全 finish_reason / reasoning_tokens。
    """
    import logging
    import src.app.llm.provider as provider

    class FakeCompletions:
        @staticmethod
        def create(**_kwargs):
            return {
                "model": "deepseek-flash",
                "choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": "",
                                         "reasoning_content": "We need answer..."}}],
                "usage": {"completion_tokens": 2000, "prompt_tokens": 1194,
                          "completion_tokens_details": {"reasoning_tokens": 2000}},
            }

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setattr(provider, "get_llm", lambda: FakeClient())
    monkeypatch.setattr("src.app.config.LLM_API_KEY", "sk-test")
    monkeypatch.setattr("src.app.config.LLM_MODEL", "deepseek-flash")
    monkeypatch.setattr("src.app.config.LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setattr("src.app.config.LLM_THINKING", "auto")

    with caplog.at_level(logging.WARNING):
        with pytest.raises(llm_io.LLMEmptyContent) as ei:
            llm_io.complete([{"role": "user", "content": "x"}], max_tokens=hm.MAX_TOKENS)

    diag = ei.value.diag
    assert diag["finish_reason"] == "length"
    assert diag["reasoning_tokens"] == 2000
    assert diag["max_tokens"] == 2000
    assert "预算耗尽" in diag["reason"]
    assert "LLM_API_KEY" not in str(ei.value)      # 绝不能误导成 key 没配
    msg = next(r.getMessage() for r in caplog.records
               if "llm_empty_content" in r.message)
    assert "finish_reason=length" in msg and "reasoning_tokens=2000" in msg


def test_empty_content_without_reasoning_blames_text_budget(monkeypatch):
    """思考已关、正文自己超预算时，不能把原因写成「推理吃光预算」。"""
    import src.app.llm.provider as provider

    class FakeCompletions:
        @staticmethod
        def create(**_kwargs):
            return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                    "usage": {"completion_tokens": 2000,
                              "completion_tokens_details": {"reasoning_tokens": 0}}}

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setattr(provider, "get_llm", lambda: FakeClient())
    monkeypatch.setattr("src.app.config.LLM_API_KEY", "sk-test")
    with pytest.raises(llm_io.LLMEmptyContent) as ei:
        llm_io.complete([{"role": "user", "content": "x"}], max_tokens=hm.MAX_TOKENS)
    assert "正文超出 MAX_TOKENS" in ei.value.diag["reason"]
    assert "思考推理" not in ei.value.diag["reason"]
    assert "调大 MAX_TOKENS" in ei.value.diag["hint"]




# ---- Radar D1 端到端写回 ----
def _seed_candidates(fake_radar, terms):
    for term, traffic, score in terms:
        fake_radar.add_term(
            term, latest_traffic=traffic, total_geo_count=1,
            geos_json='["US"]', related_json="[]", signal_score=score,
        )
        fake_radar.add_candidate(
            term, score=score, signals_json="[]", geos_json='["US"]',
            related_json="[]", traffic=traffic, geo_count=1, survival_rounds=1,
        )


def _patch_sources(monkeypatch):
    monkeypatch.setattr(fetch, "SERP_GAP_SEC", 0)
    monkeypatch.setattr(scrape_serp, "fetch_serp", lambda *a, **k: {
        "engine": "duckduckgo",
        "items": [{"url": "https://calc.example/x", "domain": "calc.example",
                   "title": "Invoice Calculator"}],
        "attempts": [],
    })
    monkeypatch.setattr(scrape_trend, "fetch_interest", lambda *a, **k: {
        "points": [{"d": "2026-01-01", "v": 50}],
        "summary": {"avg": 55, "max": 60, "last": 60, "delta": 20, "direction": "up"},
        "attempts": [],
    })


def test_run_hotwords_writes_analysis_and_manual_state_to_d1(fake_radar, monkeypatch):
    _seed_candidates(fake_radar, [
        ("free invoice calculator", 900, 10),
        ("Taylor Swift net worth", 8000, 99),
    ])
    _patch_sources(monkeypatch)

    def fake_llm(messages, **_):
        user = messages[-1]["content"]
        if "Taylor" in user:
            return "1) 真人\\n7) 结论：不做，真人姓名有侵权风险\\n8) 信号标签：无", "fake-model"
        return "1) 工具站\\n7) 结论：做，工具站能吃长尾\\n8) 信号标签：工具查询", "fake-model"

    monkeypatch.setattr(llm_io, "complete", fake_llm)
    out = hotword_graph.run_hotwords(limit=20, prompt_version="v2")

    assert out["ok"] is True
    assert out["fetched"] == 2 and out["analyzed"] == 2
    assert out["counts"].get("做") == 1 and out["counts"].get("不做") == 1

    made = fake_radar.terms["free invoice calculator"]
    rejected = fake_radar.terms["taylor swift net worth"]
    made_analysis = fake_radar.analyses["free invoice calculator"]
    rejected_status = fake_radar.statuses["taylor swift net worth"]
    assert made_analysis["result_json"] and made_analysis["prompt_version"] == "v2"
    assert made_analysis["status"] == "completed"
    assert fake_radar.statuses["free invoice calculator"]["status"] == "todo"
    assert fake_radar.statuses["free invoice calculator"]["is_favorite"] == 1
    assert rejected_status["rejected_source"] == "ai"
    assert rejected_status["rejected_at"]
    assert made["term_id"] != rejected["term_id"]


def test_run_hotwords_source_failure_only_disables_that_source(fake_radar, monkeypatch):
    for i in range(6):
        _seed_candidates(fake_radar, [(f"term {i}", 100 + i, i + 1)])
    monkeypatch.setattr(fetch, "SERP_GAP_SEC", 0)
    calls = {"serp": 0}

    def unavailable(*_args, **_kwargs):
        calls["serp"] += 1
        raise scrape_serp.SourceUnavailable("duckduckgo", "DDG unavailable", [])

    monkeypatch.setattr(scrape_serp, "fetch_serp", unavailable)
    monkeypatch.setattr(scrape_trend, "fetch_interest", lambda *a, **k: {
        "points": [], "summary": {}, "attempts": []})
    monkeypatch.setattr(llm_io, "complete",
                        lambda *_a, **_k: ("7) 结论：观望\\n8) 信号标签：无", "fake"))

    out = hotword_graph.run_hotwords(limit=10)
    assert out["fetched"] == 6 and out["analyzed"] == 6
    assert out["disabledSources"] == ["serp"]
    assert calls["serp"] == 1


def test_select_pending_excludes_curated_and_completed(fake_radar):
    for term in ("new term", "saved term", "tagged term", "rejected term", "done term"):
        fake_radar.add_term(term)
        fake_radar.add_candidate(term)
    fake_radar.set_status("saved term", status="todo", is_favorite=1)
    fake_radar.set_status("tagged term", status="new", tag="工具查询")
    fake_radar.set_status("rejected term", status="new", rejected_at="2026-11-28T00:00:00Z")
    fake_radar.set_analysis("done term", result_json="already analyzed", status="completed")

    picked = d1.select_pending(set())
    assert picked["term"] == "new term"


def test_d1_failure_stops_candidate_selection(monkeypatch):
    class BrokenD1:
        def query(self, *_args, **_kwargs):
            raise RuntimeError("D1 unavailable")

    monkeypatch.setattr(d1, "radar_database", BrokenD1())
    out = hotword_graph.run_hotwords(limit=5)
    assert out["ok"] is False
    assert "候选查询失败" in out["error"]
    assert out["items"] == [] and out["fetched"] == 0



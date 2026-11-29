# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""hotwords 域：选题雷达取数 + 热词线的取词 / 补数据 / 回写（定义 + 实现同文件）。

候选池分析（POST /hotwords）、点名重新分析（POST /analyze）与常规线（POST /run）都是
「工具编排 + LLM + 落库」，差别只在节点类型：前两者共用一个逐词子图，前者逐词回环、
后者点名单词。它用的 IO 与常规线一样是 registry 里的工具，没有绕过工具契约的旁路。
本域 7 个工具：
    get_hotwords                候选池快照（常规线 word_plan_page 用）
    next_candidate              取下一个未跟进的词（热词线每轮一次）
    resolve_term                按词名回取一条词条（点名重新分析用）
    read_examples               读人工判例（热词线每轮一次）
    fetch_serp / fetch_trend    补证据：读缓存 → 现抓 → 写回（ledger：会写缓存表）
    write_hotword_result        后置动作：正文 / 标签 / 状态回写（ledger：幂等 upsert）
本域 6 个逐词工具与逐词子图的步骤节点一一对应，对应关系只写在
services/tool_service.py 的 STEP_TOOLS（步骤名 → 工具名），节点里没有工具名字面量。
LLM 与纯判据不是工具，节点层直接复用。
「本轮走哪几步补证据、哪几个后置动作」由 graph/hotword_graph.py 的名单连线决定——
加一个证据源 = 本文件加工具 + nodes/ 加节点 + enums 加步骤名 + 两张表各加一行。
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field

from src.app.enums import CandidateStatus, ToolKind
from src.app.tools.adapters.hotwords import fetch, state_sync, wordlib, writeback
from src.app.tools.base import RuntimeTool


class HotwordsOps:
    """hotwords 域的实现：只碰 hotwords 适配器。"""

    def hotwords(self, status=CandidateStatus.DOING.value, limit=40):
        return wordlib.snapshot(status=status, limit=limit)

    def next_candidate(self, seen=()):
        return wordlib.select_pending(set(seen))

    def resolve_term(self, term):
        return wordlib.candidate_by_term(term)

    def read_examples(self):
        return wordlib.read_examples()

    def fetch_serp(self, term):
        return fetch.serp(term)

    def fetch_trend(self, term):
        return fetch.trend(term)

    def write_hotword_result(self, item, text, verdict, reason="", hints=None, model="", prompt_version=""):
        return writeback.write_result(item, text, hints, verdict, reason, model, prompt_version)

    def sync_term_status(self):
        return state_sync.sync()


class GetHotwordsTool(RuntimeTool):
    """读取选题雷达候选关键词，并返回 meta（updatedMs 抓取时间、geosOk 成功区域数、raw 原始条数）。判断有无新数据必须看 meta。doing=未跟进（candidates）；todo=待开发（radar_term_status，候选池分析判「做」的产出，word_plan_page 排产用）。"""

    tool_name = "get_hotwords"
    method = "hotwords"

    class Input(BaseModel):
        status: str = Field(CandidateStatus.DOING.value,
                            description="doing=未跟进（radar_candidates 查询）；todo=待开发（radar_term_status 过滤）")
        limit: int = Field(40, description="最多返回几条，默认 40")


class NextCandidateTool(RuntimeTool):
    """取下一个未跟进且未分析过的热词（热词线每轮调一次）；没有更多词时 result 为 null。"""

    tool_name = "next_candidate"
    method = "next_candidate"

    class Input(BaseModel):
        seen: list[str] = Field(default_factory=list,
                                description="本轮已取过的词 key，避免同一轮重复取词")


class ResolveTermTool(RuntimeTool):
    """按词名从 radar_terms 回取词条，不受候选池和跟进状态限制。「重新分析」点名网页上已有的词，不做取词时的「已收藏 / 已分析」剔除；找不到返回 null。"""

    tool_name = "resolve_term"
    method = "resolve_term"

    class Input(BaseModel):
        term: str = Field(..., description="词名；大小写与空白归一后匹配")


class ReadExamplesTool(RuntimeTool):
    """读人工「不做」标记里可喂回 AI 的判例：只人工标记、理由有泛化价值、按理由去重。"""

    tool_name = "read_examples"
    method = "read_examples"

    class Input(BaseModel):
        pass


class FetchSerpTool(RuntimeTool):
    """补 SERP 辨形证据：读 radar_term_analyses.serp_json 缓存，过期时现抓 DuckDuckGo 并写回 D1。源级不可用时 ok=False、retryable=True，编排层据此让后续词跳过该源。"""

    tool_name = "fetch_serp"
    method = "fetch_serp"
    kind = ToolKind.LEDGER.value

    class Input(BaseModel):
        term: str = Field(..., description="关键词")


class FetchTrendTool(RuntimeTool):
    """补趋势证据：读 radar_term_analyses.trend_json 缓存，过期时现抓 Google Trends 并写回 D1。源级不可用时 ok=False、retryable=True。"""

    tool_name = "fetch_trend"
    method = "fetch_trend"
    kind = ToolKind.LEDGER.value

    class Input(BaseModel):
        term: str = Field(..., description="关键词")


class WriteHotwordResultTool(RuntimeTool):
    """把分析正文、结论、信号标签和跟进状态写入 radar-db。"""

    tool_name = "write_hotword_result"
    method = "write_hotword_result"
    kind = ToolKind.LEDGER.value

    class Input(BaseModel):
        item: dict[str, Any] = Field(..., description="候选词条目（term / key / related / geos / traffic…）")
        text: str = Field(..., description="LLM 分析正文")
        verdict: str = Field(..., description="结论：做 / 观望 / 不做")
        reason: str = Field("", description="判定理由（不做时写进 radar_term_status）")
        hints: Optional[list[str]] = Field(None, description="信号标签；None = 正文里解析不出，不覆盖原标签")
        model: str = Field("", description="本次分析使用的模型")
        prompt_version: str = Field("", description="本次分析使用的提示词版本")


class SyncTermStatusTool(RuntimeTool):
    """全量对账：按 agent_pages 台账把 radar_term_status 的跟进状态补正（planned→wip / 已建页→live）。

    只升级不降级、不动未收藏词、不动人工 parked。幂等，可重复执行——修的是历史遗留
    （早期排产/建页没回写状态），正常流转由排产和建页节点即时触发，不必手动点。
    """

    tool_name = "sync_term_status"
    method = "sync_term_status"
    kind = ToolKind.LEDGER.value

    class Input(BaseModel):
        pass

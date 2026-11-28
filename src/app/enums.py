# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""全仓枚举真源：凡是「有限取值 + 业务含义」的字段，一律在此定义，禁止散落魔法值。

★2026-11-17（用户定）：以前 status="doing"、intent="general"、kind="ledger" 这类
  字符串散落在各模块，代码分析工具无法知道取值集合与含义。本模块把 site-agent
  所有枚举族集中为 ``StrEnum``：

  - 每个枚举类 = 一个字段的取值集合；每个成员 = 一个合法值，行内注释说明含义。
  - ``StrEnum`` 是 ``str`` 子类：与现有字符串比较、JSON 序列化、D1 参数绑定、
    Pydantic 字段全部兼容，替换不会改变任何线上行为（见 test_enums.py）。
  - **零项目内依赖**（只 import 标准库 enum）：tools/base.py、adapters/sql.py
    这两个叶子模块也能安全引用（守卫测试显式放行本模块）。

用法：::

    from src.app.enums import CandidateStatus, Intent

    snapshot(status=CandidateStatus.DOING)   # 等价于 status="doing"
    if intent == Intent.GENERAL: ...         # 等价于 intent == "general"

新增枚举值 = 在此加一个成员 + 注释含义；不要再在业务代码里写裸字符串。
"""

from __future__ import annotations

from enum import StrEnum


# ---------------------------------------------------------------------------
# 一、Agent 工作流
# ---------------------------------------------------------------------------
class Intent(StrEnum):
    """一轮运营的意图。llm 负责分类、tool_service 负责映射到工具集。"""

    WORD_PLAN_PAGE = "word_plan_page"      # 排产：从待开发词里选本轮建页清单（不含建页动作）
    PLAN_PROMO = "plan_promo"              # 推广排期：最新排期 + 站点清单 + 待消费事件
    FIND_BACKLINKS = "find_backlinks"      # 找外链：外链台账 + Reddit + DEV 文章
    REVIEW_METRICS = "review_metrics"      # 复盘：站点点击/GSC/页面清单，再调 LLM 分析
    ANALYZE_HOTWORDS = "analyze_hotwords"  # 热词逐词分析并回写状态（走独立入口 /hotwords，非工具）
    GENERAL = "general"                    # 通用兜底；无 LLM key 或非法意图都回退到它


# 旧意图值 → 新值。两次改名留下的旧名：select_pages（11-23 首版）→
# word_create_page（11-23 改名）→ word_plan_page（11-24 正名，因为这条线只排产不建页）。
# 留着的原因：① D1 里老版本 intent 提示词正文仍写旧值（提示词升版不发版）；
# ② 浏览器缓存、历史 run / trace / 台账里的 intent 字段都是旧值，读侧要能认。
LEGACY_INTENTS: dict[str, str] = {
    "select_pages": Intent.WORD_PLAN_PAGE.value,
    "word_create_page": Intent.WORD_PLAN_PAGE.value,
}


def normalize_intent(value: str) -> str:
    """把外部传来的意图字符串归一成当前枚举值；非法值原样返回（由调用方兜底 general）。"""
    return LEGACY_INTENTS.get(value, value)


class WorkflowStatus(StrEnum):
    """WorkflowResult 的最终状态：由 validation.is_valid 决定。"""

    SUCCESS = "success"  # 校验通过
    FAILED = "failed"    # 校验未通过（含工具全失败）


class GraphNode(StrEnum):
    """两条线的 LangGraph 节点名。用动词前缀，避免与 State 字段名同名（0.3.x 会报错）。"""

    # 常规线主图（graph/normal_graph.py）：分类 → 取数 → 校验 → 报告 / 错误
    INTENT = "classify_intent"      # 意图分类
    PROCESSING = "run_processing"   # 取数 / 调工具
    VALIDATION = "validate_result"  # 校验
    OUTPUT = "build_output"         # 生成报告
    ERROR = "handle_error"          # 终态错误处理
    # 热词循环图（graph/hotword_graph.py）：取一词 → 逐词子图 → 回环 / 汇总
    FETCH_ONE = "fetch_one"         # 问 tool 要下一个候选词
    PREPARE_TERM = "prepare_term"   # 点名分析（POST /analyze）：按词名取那一个词，不回环
    ANALYZE_WORD = "analyze_word"   # 逐词子图整体（按本轮名单连线，一个词一次调用）
    SUMMARY = "build_summary"       # 终态汇总（与常规线 build_output 对称）

    # 逐词子图内的步骤节点：LLM 之前补证据，LLM 之后做后置动作，最后落账。
    # 「本轮走哪几步」就是 hotword_graph 里的连线（名单 → 节点名）；
    # 每一步调哪个工具由 tool_service.STEP_TOOLS 决定（名单 → 工具名）。
    GATHER_SERP = "gather_serp"     # 补 SERP 辨形证据（步骤名 serp）
    GATHER_TREND = "gather_trend"   # 补 Google 趋势证据（步骤名 trend，只落库不进提示词）
    LLM_ANALYZE = "llm_analyze"     # 素材进提示词 → AI 结论 → 硬证据压结论
    WRITE_RESULT = "write_result"   # 结论回写（步骤名与之一致）
    COLLECT_WORD = "collect_word"   # 该词结果落进 results + 轮次计数

    # 建页子图（graph/page_graph.py）：一条待开发词 → 一页上线的固定串形流程
    PAGE_PLAN = "page_plan"         # 取词 + 归类站点 + 解析方案正文成页面结构
    PAGE_WRITE = "page_write"       # 分析稿 → 访客可读正文（page_content 提示词）
    PAGE_RENDER = "page_render"     # 渲染 HTML + sitemap（步骤名 render → render_files）
    PAGE_PUSH = "page_push"         # push 仓库（步骤名 push → git_push，成功即落台账）
    PAGE_VERIFY = "page_verify"     # 线上验活（步骤名 verify → check_live_page）
    PAGE_AUDIT = "page_audit"       # 建页前通读原站：判重 + 定增强/新增 + 抽风格基调


class AuditDecision(StrEnum):
    """站情校验的结论（site_audit_service.audit）。StrEnum 与旧字符串全兼容。"""

    ADD = "add"          # 原站没有同主题页，可新增
    ENHANCE = "enhance"  # 已有页正文高度重合，新页只写缺口（增强而非重复）
    SKIP = "skip"        # 已有页就是这个词，拦下新增，走增强原页


class RouteTag(StrEnum):
    """节点路由标签：edges.py 依此决定下一条边（两条线共用同一套写法）。"""

    RETRY = "retry"          # 校验没过但还能重试 → 回 processing
    COMPLETE = "complete"    # 校验通过 → output
    ERROR = "error"          # 终态失败 → error 节点
    VALIDATE = "validate"    # processing 无硬失败 → 进 validation
    LOOP = "loop"            # 热词还有词且未达上限 → 回 fetch_one
    SUMMARIZE = "summarize"  # 热词取尽 / 达上限 / D1 失败 → build_summary
    ANALYZE = "analyze"      # 取到词了 → 进逐词子图
    NEXT = "next"            # 逐词子图：LLM 出了结论 → 继续走后置动作
    STOP = "stop"            # 建页子图：前置阶段失败 / dry-run → 直接收尾，不再往后走
    COLLECT = "collect"      # 逐词子图：LLM 失败 / 没有后置动作 → 直接落账


class PageBuildStep(StrEnum):
    """建页子图的固定步骤（graph/page_graph.py），与 HotwordStep 同一口径：

    图连线（page_graph.py）、工具路由表（tool_service.PAGE_STEP_TOOLS）共用。
    pick / classify / build / write 是纯业务（D1 读分析正文 + LLM 归类 + 解析方案正文 + 写作正文），
    不经 registry；render / push / verify 才是工具步骤。
    """

    PICK = "pick"        # 从 D1 todo 状态池取词（连带 radar_term_analyses 分析正文）
    CLASSIFY = "classify"  # LLM 归类到已有子站（extraction 的 target_site + 规则兜底）
    BUILD = "build"      # 解析方案正文成页面结构（slug/title/sections/faq）
    WRITE = "write"      # 让 LLM 按访客口吻重写正文，并拦下仍是分析稿的内容
    AUDIT = "audit"      # 通读原站判重：纯业务（读已 clone 的仓库），不经 registry
    RENDER = "render"    # render_files：渲染 + sitemap + git add
    PUSH = "push"        # git_push：推送触发构建（成功即落 agent_pages）
    VERIFY = "verify"    # check_live_page：线上验活，成功置 verified


class HotwordStep(StrEnum):
    """逐词链路的步骤名，四处共用这一个口径：

    图连线名单（graph/hotword_graph.py 的 EVIDENCE_STEPS / POST_STEPS）、
    降级集合（state.degrade.disabled）、词结果 evidence 键、
    工具路由表（services/tool_service.py 的 STEP_TOOLS）。
    节点只说步骤名，registry 里的工具名只出现在路由表里。
    """

    FETCH = "fetch"                # 取下一个候选词：每轮必做，不进可选名单
    RESOLVE = "resolve"             # 按词名回取那一个词（POST /analyze 的单词语义）
    EXAMPLES = "examples"          # 读人工判例：每轮一次，不进可选名单
    SERP = "serp"                  # 可选证据步骤：补 SERP 竞争度
    TREND = "trend"                # 可选证据步骤：补 30 天搜索趋势
    WRITE_RESULT = "write_result"  # 可选后置动作：AI 结论回写 Radar D1


class TraceName(StrEnum):
    """两条线运行入口的 LangSmith 根 span 名（在 @observed 声明处引用）。"""

    WORKFLOW_RUN = "site-agent:workflow-run"  # 常规线一轮（POST /run）
    HOTWORD_RUN = "site-agent:hotword-run"    # 热词线一轮（POST /hotwords）
    ANALYZE_RUN = "site-agent:analyze-run"    # 点名重新分析一个词（POST /analyze）
    PAGE_RUN = "site-agent:page-run"          # 建页线一轮（POST /page，一条词一页）


class ToolKind(StrEnum):
    """工具副作用分级。写在 RuntimeTool.kind，决定编排时的信任级别。"""

    READ = "read"      # 只读，无副作用（缺省）
    LEDGER = "ledger"  # 写 D1 台账 / Agent 私有运行标记 KV / 本地文件，可重复执行（幂等）
    WRITE = "write"    # 不可逆的外部动作（git push / 空提交重推构建 / 发 DEV 文章 / 发通知）


class LlmThinking(StrEnum):
    """DeepSeek 思考模式开关（LLM_THINKING 环境变量）。"""

    AUTO = "auto"  # 默认：仅当 base_url 指向 DeepSeek 时关闭思考
    OFF = "off"    # 强制关闭思考
    ON = "on"      # 保留思考（需自行调大 max_tokens）


class MemoryBackend(StrEnum):
    """LangGraph checkpointer 后端（MEMORY_BACKEND 环境变量）。"""

    MEMORY = "memory"  # 进程内，重启即丢（本地 / 测试默认）
    SQLITE = "sqlite"  # 落盘，配合 Render 的 /data 持久卷


# ---------------------------------------------------------------------------
# 二、候选词 / 热词整理（与 Console / Radar 共用 radar-db D1）
# ---------------------------------------------------------------------------
class CandidateStatus(StrEnum):
    """Radar D1 候选池的过滤状态：get_hotwords 的 status 参数。

    candidates 表记录候选进入与退出；radar_term_status 独立记录人工整理状态。
    doing / live 是候选接口的投影过滤值，不写入人工状态列。
    """

    DOING = "doing"  # 未跟进 / 待处理；老条目无 status 字段时按 doing 处理，不能丢
    LIVE = "live"    # 已上线成站，过滤掉（与 CurationStatus.LIVE 同义）


class CurationStatus(StrEnum):
    """radar_term_status 的人工跟进状态，与 Console 共用同一组 D1 字段。

    SAVED 仅是 Agent 输出中的展示投影（is_favorite=1 且状态仍为 new/watching），
    不会写入 D1 status 列；其余成员对应 D1 中实际存储的状态。
    """

    NEW = "new"          # 新词，尚未人工整理
    WATCHING = "watching"  # 已关注
    SAVED = "saved"        # Agent 输出中的收藏展示态，不写入 D1 status
    TODO = "todo"          # 待开发：Agent 判定「可以做」后自动置入
    WIP = "wip"            # 开发中
    LIVE = "live"          # 已上线
    PARKED = "parked"      # 暂时搁置
    DONE = "done"          # 已完成
    IGNORED = "ignored"    # 已忽略


class RejectSource(StrEnum):
    """「不做」标记（radar_term_status 的 rejected 字段）的来源。人工优先：AI 重复判定不改人工原因。"""

    AI = "ai"        # site-agent 分析后判「不做」
    MANUAL = "manual"  # 人工标记


class HintName(StrEnum):
    """常青信号标签（第 8 节信号标签 / aihints 白名单），最多取 3 个。"""

    TOOL_QUERY = "工具查询"      # 工具检索类需求
    PRICE_SPEC = "价格规格"      # 价格 / 规格查询
    SCHEDULE_DATE = "日程日期"   # 日程 / 日期类
    ELIGIBILITY = "资格政策"     # 资格 / 政策类
    HOW_TO = "用法教程"          # 用法 / 教程类
    COMPARISON = "对比评测"      # 对比 / 评测类


class Verdict(StrEnum):
    """热词 AI 结论。空串代表「解析不出结论」（不是枚举成员，保持原语义）。"""

    DO = "做"          # 判定可做 → 写 radar_term_status(status=todo, is_favorite=1)
    WATCH = "观望"     # 暂不写状态，只留正文与信号标签
    SKIP = "不做"      # 写 rejected(source=ai)
    UNDECIDED = "未定"  # 统计展示占位：正文里解析不出结论时计入此类


class AnalysisPhase(StrEnum):
    """单词分析写入账本（WriteLog.phase）的阶段，用于定位写到哪一步失败。"""

    SERP = "serp"        # 抓 SERP 竞争度
    TREND = "trend"      # 抓 30 天趋势
    ANALYSIS = "analysis"  # LLM 分析（默认）


class SearchTimeframe(StrEnum):
    """Reddit 搜索时间窗（外部 API 参数，单一合法值）。"""

    WEEK = "week"  # 近一周


# ---------------------------------------------------------------------------
# 三、台账 / D1 表字段口径
# ---------------------------------------------------------------------------
class EventStatus(StrEnum):
    """agent_events.status：事件消费状态。"""

    PENDING = "pending"    # 新事件待消费
    CONSUMED = "consumed"  # 已消费


class EventKind(StrEnum):
    """agent_events.kind：事件类型，get_pending_events 按此过滤。"""

    HOTWORDS_READY = "hotwords-ready"      # 新热词就绪
    PAGES_DEPLOYED = "pages-deployed"      # 新页上线
    PROMO_SCHEDULED = "promo-scheduled"    # 排期完成
    BACKLINKS_FOUND = "backlinks-found"    # 发现外链
    METRICS_READY = "metrics-ready"        # 指标就绪
    REFLECTION = "reflection"              # 复盘
    INDEXING_QUEUED = "indexing-queued"    # 待收录（publishing_tools 写入）


class ReportKind(StrEnum):
    """agent_reports.kind：报告 / 排期类型，唯一键 (report_date, kind)。"""

    DAILY = "daily"  # 日报（默认）
    WEEKLY = "weekly"  # 周报
    PLAN = "plan"      # 推广排期


class PlanStatus(StrEnum):
    """推广排期写入结果（write_promo_slot 的 result.status）。"""

    SCHEDULED = "scheduled"  # 追加成功
    SKIPPED = "skipped"      # 同日同渠道已存在，跳过


class PageStatus(StrEnum):
    """agent_pages.status：内容页生命周期。"""

    PLANNED = "planned"      # 排产已入选、页面尚未建（建页线优先消费此状态）
    GENERATED = "generated"  # 已生成（默认）
    DEPLOYED = "deployed"    # 已部署
    INDEXED = "indexed"      # 已收录
    VERIFIED = "verified"    # 已验活
    FAILED = "failed"        # 失败（all 查询排除此项）


class ClassifyBy(StrEnum):
    """建页目标站点的判定来源（运行态字段 state.classify_by，不落表）。"""

    PLAN = "plan"  # 排产计划已给定（优先，不再重判）
    LLM = "llm"    # extraction 的 LLM 归类
    RULE = "rule"  # 站点名 / 关键词规则兜底
    NONE = "none"  # 归不进任何已有站


class ContentSource(StrEnum):
    """建页正文的来源（运行态字段 state.content_by，不落表）。

    决定「这一页的正文是写出来的还是直接抄的分析稿」——后者只允许出现在预览里当
    兜底，一旦含内部分析用语就拦在渲染之前。
    """

    LLM = "llm"            # page_content 提示词按访客口吻重写
    DRAFT = "draft"        # 没写成，沿用解析出的分析稿（渲染前另有校验）


class BacklinkStatus(StrEnum):
    """agent_backlinks.status：外链台账状态。"""

    DRAFT = "draft"        # 草稿（默认）
    APPROVED = "approved"  # 已批准
    PUBLISHED = "published"  # 已发布
    DEAD = "dead"          # 失效（台账查询过滤掉）


class BacklinkChannel(StrEnum):
    """agent_backlinks.channel：外链来源渠道。"""

    DEVTO = "devto"        # DEV Community
    REDDIT = "reddit"      # Reddit
    DIRECTORY = "directory"  # 目录站


class PageQueryMode(StrEnum):
    """页面清单查询模式（get_page_inventory 的 mode）。"""

    ALL = "all"          # 全部去重（排除 failed）
    RECENT = "recent"    # 最近上线
    NEW = "new"          # 近 30 天新页（默认）
    REVIEW = "review"    # 上线满 7 天待复盘
    PLANNED = "planned"  # 排产入选待建（建页线 pick_word 的取词来源，非工具入参）


class LedgerStrategy(StrEnum):
    """台账写入策略（LedgerSpec.strategy）。"""

    UPSERT = "upsert"  # 冲突即覆盖（默认）
    IGNORE = "ignore"  # 冲突即丢弃（重复通知不把 consumed 改回 pending）
    LOOKUP = "lookup"  # 先 SELECT 再决定 UPDATE / INSERT（给老表补登）


class TrackEvent(StrEnum):
    """埋点事件类型（tool-proxy 写入，agent 的 click_stats / stats 只读镜像）。"""

    PAGE_VIEW = "page_view"  # 页面浏览
    CLICK = "click"          # 按钮点击
    OUTBOUND = "outbound"    # 外链点击
    SUBMIT = "submit"        # 表单提交
    AUTH = "auth"            # Google 轻登录（仅服务端写入）


class SerpVerdict(StrEnum):
    """SERP 抓取结果判定（serp_verdict），供红线判断与诊断。"""

    ITEMS = "items"          # 真结果
    EMPTY = "empty"          # 真空结果
    CHALLENGE = "challenge"  # 202 挑战页 / 解析为空
    ERROR = "error"          # 其他 HTTP 失败


class DevtoStatus(StrEnum):
    """DEV Community 发布适配器的返回状态。"""

    BLOCKED = "blocked"    # 未配 DEVTO_API_KEY
    FAILED = "failed"      # 请求异常或非 200/201
    PUBLISHED = "published"  # 发布成功


class SerpEngine(StrEnum):
    """SERP 引擎标识（旧值兼容，只有两种）。"""

    DUCKDUCKGO = "duckduckgo"
    DUCKDUCKGO_LITE = "duckduckgo-lite"


class PromptTask(StrEnum):
    """D1 prompts 表的 task 分类；*_user 是同一任务的 human 模板。"""

    INTENT = "intent"
    INTENT_USER = "intent_user"
    EXTRACTION = "extraction"
    EXTRACTION_USER = "extraction_user"
    HOTWORDS = "hotwords"
    HOTWORDS_USER = "hotwords_user"
    REVIEW_METRICS = "review_metrics"
    PROMO_ARTICLE = "promo_article"
    WORD_PLAN_PAGE = "word_plan_page"
    PAGE_CONTENT = "page_content"

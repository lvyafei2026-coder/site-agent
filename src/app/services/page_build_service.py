# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用；详见 LICENSE.

"""建页线的纯业务：取词 / 归类 / 解析方案正文成页面结构。

由 nodes/page_nodes.py 调用，与热词线的 hotword_service 对称：
工具步骤（render / push / verify）经 tool_service 分发到 registry，这里的三个函数
不进 registry——它们是「LLM 与判据」这类横切能力，不是工具。

★解析是「尽力而为 + 确定性兜底」：ai:v3 正文的 8 小节只认「数字) 标题」的形状、
  不写死节名（节名可变，verdict_of 同一原则）；一节都认不出来就整篇当单节，
  解析永不抛错——建页失败必须落在明确的一步（render / push / verify），不能坏在解析。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from src.app.config import SITES
from src.app.enums import ClassifyBy, Intent, PageQueryMode
from src.app.services.extraction_service import extraction_service
from src.app.tools.adapters.cloudflare import database
from src.app.tools.adapters.hotwords import d1

term_key = d1.term_key
from src.app.tools.adapters.cloudflare.sql import PAGE_QUERIES, Sql

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_NUM_HEADING = re.compile(r"(?:^|\n)\s*\d+\)\s*([^\n]{2,40})\n?")
_MAX_PARAS = 6          # 每节最多几段
_MAX_SECTIONS = 8       # 最多几节
_MAX_PARA_CHARS = 400   # 单段字符上限（超出截断，防一节灌爆页面）


def slugify(term: str) -> str:
    """热词 → 页面 slug：小写连字符，60 字符收口。空词给占位（render 侧还会再校验）。"""
    return (_SLUG_RE.sub("-", term_key(term)).strip("-") or "page")[:60].strip("-") or "page"


def _paragraphs(block: str) -> list[str]:
    out: list[str] = []
    for raw in re.split(r"\n\s*\n", str(block or "")):
        p = re.sub(r"\s+", " ", raw).strip().lstrip("-•* ").strip()
        if len(p) < 20:            # 标题行、空行、过短的碎片不当正文段
            continue
        out.append(p[:_MAX_PARA_CHARS])
        if len(out) >= _MAX_PARAS:
            break
    return out


def parse_page(term: str, text: str) -> dict[str, Any]:
    """ai:v3 方案正文 → 页面结构。任何输入都返回可用 dict，不抛错。

    切分按「数字) 节标题」的形状；认不出节就整篇单节。description / intro 取正文
    开头，FAQ 正文里没有结构化来源，恒为空（模板对空 FAQ 的渲染已验证）。
    """
    body = str(text or "").strip()
    paras_all = _paragraphs(body)
    intro = paras_all[0] if paras_all else f"About {term}."

    sections: list[dict[str, Any]] = []
    parts = _NUM_HEADING.split(body)
    # split 带捕获组：[前文, 标题1, 正文1, 标题2, 正文2, ...]
    for i in range(1, len(parts) - 1, 2):
        heading = re.sub(r"\s+", " ", parts[i]).strip().strip("：:")
        paras = _paragraphs(parts[i + 1])
        if heading and paras:
            sections.append({"heading": heading[:40], "paragraphs": paras})
    if not sections:               # 兜底：整篇单节，标题用热词本身
        if paras_all:
            sections.append({"heading": term_key(term)[:40] or "Overview",
                             "paragraphs": paras_all})
    sections = sections[:_MAX_SECTIONS]

    return {
        "slug": slugify(term),
        "title": (term_key(term).title() or term)[:70],
        "description": (intro or f"Guide to {term}.")[:160],
        "h1": (term_key(term).title() or term)[:70],
        "intro": intro,
        "sections": sections,
        "faq": [],
    }


def _site_from_rule(term: str) -> str:
    """规则兜底：热词命中站点名 / brand 词根 / 语义别名就归它（LLM 不可用或归错时用）。

    ★别名按整串短语匹配（term_key 后整串 in）：beaver-moon 的别名 "november full moon"
      能整串命中该词；单词级 "moon"/"full" 不拆开做 token，否则会误伤 clocksgoback
      的 full moon 页。站点名/brand 仍按原词根匹配（≥4 字符），兼容既有归类。
    """
    t = term_key(term)
    for site in SITES.values():
        tokens = {term_key(site.name), *term_key(site.brand).split()}
        tokens = {x for x in tokens if len(x) >= 4}
        if any(tok and tok in t for tok in tokens):
            return site.name
        if any(term_key(alias) in t for alias in site.aliases if term_key(alias)):
            return site.name
    return ""


def valid_site(name: str) -> str:
    """台账或调用方给的站点名，只认已登记的子站；非法一律当「没给」（回退现场归类）。

    排产与建页是两条线，台账里可能留着改过名/删掉的站，不能拿它直接去渲染。
    """
    return name if name in SITES else ""


def classify_site(term: str, text: str = "") -> dict[str, Any]:
    """把热词归类到已有子站。LLM（extraction 的 target_site）优先，规则兜底。

    返回 {site, by}：site 为空串 = 归不进任何已有站 → 走「建新站」（本轮跳过）。
    LLM 的输入是站点清单 + 热词 + 方案摘要，不是用户原始请求——归类只看这三样。
    """
    # brand 是访客可见站名，别名是归类线索（如 beaver-moon 接 november full moon）。
    # 两者一起给 LLM，避免它只按站名面值判断、把语义相近的词误判成「无匹配站」。
    sites_line = "；".join(
        f"{s.name}({s.brand}{'；别名：' + '、'.join(s.aliases) if s.aliases else ''})"
        for s in SITES.values())
    brief = re.sub(r"\s+", " ", str(text or ""))[:300]
    # ★措辞不得复刻 D1 里受管模板的行（test_prompts 守卫）：这段是发给
    #   extraction 的归类请求，不是提示词模板——字段名换成自有叫法。
    ask = (f"站点清单：{sites_line}\n待归类词：{term}\n方案摘要：{brief}\n"
           "只输出清单里最匹配的站点名；都不合适就输出空。")
    extracted = extraction_service.extract(ask, Intent.WORD_PLAN_PAGE.value)
    site = extracted.get("target_site", "").strip()
    by = ClassifyBy.LLM.value
    if site not in SITES:
        site = _site_from_rule(term)
        by = ClassifyBy.RULE.value
    if site and site not in SITES:     # 兜底结果也必须合法，绝不信 LLM 的自由文本
        site, by = "", ClassifyBy.NONE.value
    return {"site": site, "by": by}


def _planned_rows(limit: int = 5) -> list[dict[str, Any]]:
    """排产入选待建的行，按写入顺序（= 排产给的优先级）返回。D1 错误直接上抛。"""
    query = PAGE_QUERIES[PageQueryMode.PLANNED.value]
    return database.query(f"{query.sql} LIMIT ?", [limit]) or []


def pick_word(term: Optional[str] = None) -> Optional[dict[str, Any]]:
    """取一条要建页的词，正文从 radar-db.radar_term_analyses 读取。

    显式给 term 就只查该词；否则先读排产计划，再按待开发状态的更新时间取队列。
    没有分析正文的词跳过，避免未分析词进入建页流程。
    """
    if term:
        text = d1.analysis_text(term)
        return {"term": term, "text": text} if text else None
    for row in _planned_rows():
        current = str(row.get("keyword") or "")
        if not current:
            continue
        text = d1.analysis_text(current)
        if text:
            return {"term": current, "text": text, "site": str(row.get("site") or "")}
    for row in d1.todo_rows():
        current = str(row.get("term") or "")
        if not current:
            continue
        text = d1.analysis_text(current)
        if text:
            return {"term": current, "text": text}
    return None

def retarget_planned_site(term: str, text: str = "") -> dict[str, Any]:
    """重新分析后重判目标站：命中已有站就改该词待建行的 site。

    ★只在「点名重新分析」（POST /analyze）的收尾调用，批量候选池分析不碰台账——
      那批词还没有 planned 行，改了也是空操作。

    判定复用 classify_site（规则别名 + LLM 清单），正文优先用本次分析新写的内容；没传就从 radar-db 读取。结果分三种：
      - 命中已有站且与台账不同 → UPDATE agent_pages，返回 {changed:True, site, by}
      - 命中但和台账一样 → {changed:False, site, by}（幂等，不写）
      - 判不出站（无匹配）→ {changed:False, site:"", by}，保留原新建站行

    fail-soft：归类/D1 写失败都不抛给 analyze 主流程——重判是增强，不能让一条词
    的分析整轮报失败；错误进 reason 由前端展示。
    """
    out: dict[str, Any] = {"changed": False, "site": "", "by": ClassifyBy.NONE.value,
                           "term": term}
    try:
        body = text or d1.analysis_text(term)
        cls = classify_site(term, body)
    except Exception as exc:  # noqa: BLE001 - 归类失败不打断 analyze
        out["reason"] = f"站点重判失败：{str(exc)[:120]}"
        log.warning("站点重判归类异常 %s：%s", term, str(exc)[:120])
        return out
    site = str(cls.get("site") or "")
    out["by"] = str(cls.get("by") or ClassifyBy.NONE.value)
    if not site:                      # 仍判无匹配 → 保持原来的新建站行
        out["reason"] = "未匹配到已有站，保留新建站方案"
        return out
    out["site"] = site
    try:
        # UPDATE 只动 planned 行；若该词不在待建台账（如从候选池点名分析）影响 0 行，
        # 仍把判定结果返回给前端参考，不报错。
        database.execute(Sql.RETARGET_PLANNED_SITE, [site, term])
        out["changed"] = True
    except Exception as exc:  # noqa: BLE001 - D1 写失败不打断 analyze
        out["reason"] = f"目标站回写失败：{str(exc)[:120]}"
        log.warning("待建行目标站回写失败 %s→%s：%s", term, site, str(exc)[:120])
    return out



def list_pages(q: str = "", site: str = "", status: str = "", limit: int = 200) -> dict[str, Any]:
    """读取 radar-db 中已上线页面及站点计数。"""
    where = ["status IN ('deployed', 'indexed', 'verified')"]
    params: list[Any] = []
    if q.strip():
        where.append("(keyword LIKE ? OR slug LIKE ?)")
        params.extend([f"%{q.strip()[:80]}%", f"%{q.strip()[:80]}%"])
    if site.strip():
        where.append("site = ?")
        params.append(site.strip()[:80])
    if status in {"deployed", "indexed", "verified"}:
        where.append("status = ?")
        params.append(status)

    limit = max(1, min(int(limit or 200), 500))
    rows = database.query(
        "SELECT site, keyword, slug, status, created_at FROM agent_pages WHERE "
        + " AND ".join(where) + " ORDER BY created_at DESC LIMIT ?",
        [*params, limit],
    )
    sites = database.query(
        "SELECT site, COUNT(*) AS n FROM agent_pages "
        "WHERE status IN ('deployed', 'indexed', 'verified') "
        "GROUP BY site ORDER BY site"
    )
    return {
        "ok": True,
        "rows": [{
            "site": row.get("site") or "",
            "keyword": row.get("keyword") or "",
            "slug": row.get("slug") or "",
            "status": row.get("status") or "",
            "createdAt": int(row.get("created_at") or 0),
        } for row in rows],
        "sites": [{"site": row["site"], "n": int(row.get("n") or 0)}
                  for row in sites if row.get("site")],
        "limit": limit,
    }


def todo_pool_size() -> int:
    """待开发池大小（汇总/日志用），直接统计 radar-db。"""
    return d1.todo_count()

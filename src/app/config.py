# Copyright (c) 2026 lvyafei · https://toolara.dev
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# 非商业授权：可学习、研究、修改、非商业使用；禁止商业使用。详见 LICENSE.

"""集中配置：Settings 单例（全部来自 .env）+ 站群清单 + 意图兼容别名。

所有模块只 import `settings` 或本文件的常量，不各自读 .env。
站群清单在 config/sites.json（SITES_FILE 可覆盖），域名只有 FLEET_DOMAIN 一处。

★2026-11-17：意图/提示词 task 等枚举的唯一真源已移到 src.app.enums；本文件的
INTENTS 是「由 Intent 派生的别名，供既有引用。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from src.app.enums import Intent, LlmThinking, MemoryBackend, PromptTask

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = PROJECT_ROOT / "templates"


def env(key: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(key, default)
    if required and not value:
        raise RuntimeError(f"缺少必需环境变量：{key}")
    return value or ""


@dataclass(slots=True)
class Settings:
    """进程级开关，全部来自 .env。"""

    project_name: str = "site-agent"
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    memory_backend: str = os.getenv("MEMORY_BACKEND", MemoryBackend.MEMORY.value).lower()
    database_url: str = os.getenv("DATABASE_URL", "")
    langsmith_tracing: bool = os.getenv("LANGSMITH_TRACING", "false").lower() == "true"
    langsmith_endpoint: str = os.getenv("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
    langsmith_api_key: str = os.getenv("LANGSMITH_API_KEY", "")
    langsmith_project: str = os.getenv("LANGSMITH_PROJECT", "site-agent")
    langsmith_project_url: str = os.getenv("LANGSMITH_PROJECT_URL", "")
    default_prompt_versions: dict[str, str] | None = None
    max_validation_retries: int = int(env("MAX_VALIDATION_RETRIES", "2"))

    def __post_init__(self) -> None:
        if self.default_prompt_versions is None:
            self.default_prompt_versions = {
                PromptTask.INTENT.value: "v1", PromptTask.INTENT_USER.value: "v1",
                PromptTask.EXTRACTION.value: "v1", PromptTask.EXTRACTION_USER.value: "v1",
                PromptTask.HOTWORDS.value: "v2", PromptTask.HOTWORDS_USER.value: "v2",
                PromptTask.REVIEW_METRICS.value: "v1",
                PromptTask.PROMO_ARTICLE.value: "v2",
                PromptTask.WORD_PLAN_PAGE.value: "v4",
                PromptTask.PAGE_CONTENT.value: "v1",
            }


settings = Settings()
INTENTS: tuple[str, ...] = tuple(i.value for i in Intent)

FLEET_DOMAIN = env("FLEET_DOMAIN", "toolara.dev")


@dataclass(frozen=True)
class SiteConfig:
    """一个站点的部署目标。"""

    name: str
    repo_name: str
    subdomain: str = ""
    brand: str = ""
    lang: str = "en"
    branch: str = "main"
    daily_limit: int = 5
    asset_dir: str = "public"
    aliases: tuple[str, ...] = ()

    @property
    def host(self) -> str:
        return f"{self.subdomain}.{FLEET_DOMAIN}" if self.subdomain else FLEET_DOMAIN

    @property
    def repo(self) -> str:
        return f"{env('GH_ORG', required=True)}/{self.repo_name}"

    @property
    def url(self) -> str:
        return f"https://{self.host}"


SITES_FILE = Path(env("SITES_FILE", str(PROJECT_ROOT / "config" / "sites.json")))


def load_sites(path: Path = SITES_FILE) -> dict[str, SiteConfig]:
    """读取站点清单。"""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    sites = [
        SiteConfig(
            name=item["name"],
            repo_name=item.get("repo") or item["name"],
            subdomain=item.get("subdomain", item["name"]),
            brand=item.get("brand", ""),
            lang=item.get("lang", "en"),
            branch=item.get("branch", "main"),
            daily_limit=int(item.get("daily_limit", 5)),
            asset_dir=item.get("asset_dir") or "public",
            aliases=tuple(item.get("aliases") or ()),
        )
        for item in raw["sites"]
    ]
    names = [s.name for s in sites]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"{path} 里站点重名：{dupes}")
    return {s.name: s for s in sites}


SITES: dict[str, SiteConfig] = load_sites()

# Cloudflare 数据源：业务 D1 与埋点 D1 分离。
CF_ACCOUNT_ID = env("CF_ACCOUNT_ID", "")
KV_NAMESPACE_ID = env("KV_NAMESPACE_ID", "")
CF_API_TOKEN = env("CF_API_TOKEN", "")
RADAR_DB_ID = env("RADAR_DB_ID", "3ee65aec-e671-41ce-9d09-249cf5a59a1a")
CLICKS_DB_ID = env("CLICKS_DB_ID") or "07a8858a-b269-4680-9059-b336ccf6fc4b"
CONTACT_EMAIL = env("CONTACT_EMAIL", f"hello@{FLEET_DOMAIN}")

REPO_DIR = Path(env("AGENT_STATE_DIR", str(PROJECT_ROOT / "data"))) / "repos"
REPO_DIR.mkdir(parents=True, exist_ok=True)

LLM_API_KEY = env("LLM_API_KEY", "")
LLM_BASE_URL = env("LLM_BASE_URL", "")
LLM_MODEL = env("LLM_MODEL", "deepseek-flash")
LLM_THINKING = env("LLM_THINKING", LlmThinking.AUTO.value)
DEEPSEEK_PLATFORM_TOKEN = env("DEEPSEEK_PLATFORM_TOKEN", "")
DEEPSEEK_API_KEY_NAME = env("DEEPSEEK_API_KEY_NAME", "site-agent")

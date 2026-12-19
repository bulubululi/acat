"""搜索来源分级、官方来源识别和日期解析。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

OFFICIAL_DOMAINS = (
    "openai.com", "chatgpt.com", "ai.google.dev", "developers.googleblog.com",
    "blog.google", "deepmind.google", "llama.com", "ai.meta.com",
    "qwenlm.github.io", "qwen.ai", "learn.microsoft.com",
    "azure.microsoft.com", "microsoft.com", "deepseek.com",
    "api-docs.deepseek.com", "mistral.ai", "anthropic.com",
    "docs.anthropic.com", "claude.com", "x.ai",
    # 语言/框架/开发工具的官方站点（不限于 AI 模型）
    "rust-lang.org", "python.org", "go.dev", "golang.org", "nodejs.org",
    "typescriptlang.org", "react.dev", "vuejs.org", "angular.dev",
    "ruby-lang.org", "php.net", "kotlinlang.org", "docs.oracle.com",
    "deno.land", "deno.com", "bun.sh", "docker.com", "kubernetes.io",
    "postgresql.org", "sqlite.org", "mysql.com", "git-scm.com",
    "maven.apache.org", "gradle.org",
)
OFFICIAL_GITHUB_ORGS = {
    "meta-llama", "openai", "qwenlm", "deepseek-ai", "microsoft",
    "google", "google-deepmind", "mistralai", "anthropics", "xai-org",
    "rust-lang", "python", "golang", "nodejs", "denoland", "oven-sh",
    "vuejs", "angular", "facebook", "docker", "kubernetes", "postgres",
    "redis", "rails", "php", "ruby",
}
# 内容农场/明显低质来源：搜索结果里直接跳过。
LOW_QUALITY_DOMAINS = (
    "friday-go.icu",
)
REPUTABLE_DOMAINS = (
    "wikipedia.org", "reuters.com", "theverge.com", "techcrunch.com",
    "arstechnica.com", "36kr.com", "infoq.cn", "arxiv.org", "huxiu.com",
    "jiqizhixin.com", "qbitai.com", "huggingface.co",
)
SECONDARY_DOMAINS = (
    "csdn.net", "zhihu.com", "juejin.cn", "aibase.com", "taobao.com",
    "sohu.com", "baijiahao.baidu.com", "163.com", "sina.com.cn",
    "qq.com", "x.com", "weibo.com", "bilibili.com", "toutiao.com",
)

# (family, regex, official site, official query term)
_FAMILIES = (
    ("qwen", re.compile(r"\bqwen", re.IGNORECASE), "qwenlm.github.io", "Qwen"),
    ("gemma", re.compile(r"\bgemma", re.IGNORECASE),
     "developers.googleblog.com", "Gemma"),
    ("phi", re.compile(r"\bphi(?:[- ]?\d|\b)", re.IGNORECASE),
     "learn.microsoft.com", "Phi"),
    ("llama", re.compile(r"\bllama", re.IGNORECASE), "llama.com", "Llama"),
    ("gpt-oss", re.compile(r"\bgpt[\s_-]?oss", re.IGNORECASE),
     "openai.com", "gpt-oss"),
    ("deepseek", re.compile(r"\bdeepseek", re.IGNORECASE),
     "deepseek.com", "DeepSeek"),
    ("mistral", re.compile(r"\bmistral", re.IGNORECASE),
     "mistral.ai", "Mistral"),
    ("anthropic", re.compile(r"\b(?:anthropic|claude)", re.IGNORECASE),
     "anthropic.com", "Claude"),
    ("openai", re.compile(r"\bopenai", re.IGNORECASE), "openai.com", "OpenAI"),
)
_ISO_DATE = re.compile(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b")
_RELATIVE_CN = re.compile(r"(\d+)\s*(分钟|小时|天|周|个月|月|年)前")
_RELATIVE_EN = re.compile(
    r"(\d+)\s*(minute|hour|day|week|month|year)s?\s+ago", re.IGNORECASE)


def _hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _host_matches(host: str, domains) -> bool:
    return any(host == domain or host.endswith("." + domain)
               for domain in domains)


def source_tier(url: str, extra_official_domains=()):
    """返回 (score, label)：官方 3，媒体 2，普通 1，二手 0，低质量 -1。"""
    host = _hostname(url)
    path = (urlsplit(url).path or "").lower()
    if _host_matches(host, LOW_QUALITY_DOMAINS):
        return -1, "低质量"
    if extra_official_domains and _host_matches(host, extra_official_domains):
        return 3, "官方"
    if _host_matches(host, OFFICIAL_DOMAINS):
        return 3, "官方"
    if host == "github.com":
        parts = [part for part in path.split("/") if part]
        if parts and parts[0].lower() in OFFICIAL_GITHUB_ORGS:
            return 3, "官方"
    if _host_matches(host, REPUTABLE_DOMAINS):
        return 2, "媒体"
    if _host_matches(host, SECONDARY_DOMAINS):
        return 0, "二手"
    return 1, "普通"


def model_families(text: str, max_families=None):
    families = []
    for family, regex, _domain, _term in _FAMILIES:
        if family in families:
            continue
        if regex.search(text or ""):
            families.append(family)
            if max_families and len(families) >= max_families:
                break
    return families


def official_queries(text: str, max_families: int = 3):
    """按检测到的模型家族生成 site: 官方域名的补搜 query。"""
    queries = []
    seen = set()
    for family, _regex, domain, term in _FAMILIES:
        if family not in model_families(text):
            continue
        key = (domain, term)
        if key in seen:
            continue
        seen.add(key)
        queries.append(f"site:{domain} {term}")
        if len(queries) >= max_families:
            break
    return queries


def parse_date(value) -> float:
    """解析 ISO/常见日期/中英文相对时间，返回 UTC 时间戳；失败返回 0。"""
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    match = _ISO_DATE.search(text)
    if match:
        try:
            return datetime(
                int(match.group(1)), int(match.group(2)), int(match.group(3)),
                tzinfo=timezone.utc).timestamp()
        except ValueError:
            return 0
    now = datetime.now(timezone.utc)
    match = _RELATIVE_CN.search(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        if unit == "分钟":
            delta = timedelta(minutes=amount)
        elif unit == "小时":
            delta = timedelta(hours=amount)
        elif unit == "天":
            delta = timedelta(days=amount)
        elif unit == "周":
            delta = timedelta(weeks=amount)
        elif unit in ("个月", "月"):
            delta = timedelta(days=30 * amount)
        else:
            delta = timedelta(days=365 * amount)
        return (now - delta).timestamp()
    match = _RELATIVE_EN.search(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if unit == "minute":
            delta = timedelta(minutes=amount)
        elif unit == "hour":
            delta = timedelta(hours=amount)
        elif unit == "day":
            delta = timedelta(days=amount)
        elif unit == "week":
            delta = timedelta(weeks=amount)
        elif unit == "month":
            delta = timedelta(days=30 * amount)
        else:
            delta = timedelta(days=365 * amount)
        return (now - delta).timestamp()
    return 0

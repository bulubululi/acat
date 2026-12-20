"""SearXNG 搜索后端：返回结构化搜索结果，页面级引用由 web_read 负责。"""
from __future__ import annotations

import json
import re
import urllib.parse

from . import _http_search

TIMEOUT = _http_search.TIMEOUT
USER_AGENT = "acat/3.44 (SearXNG)"
VALID_TIME_RANGES = {"day", "week", "month", "year"}


def available(cfg) -> bool:
    return bool(
        getattr(cfg, "web", True)
        and (getattr(cfg, "searxng_url", "") or "").strip())


def _language(query: str, cfg) -> str:
    configured = (getattr(cfg, "searxng_language", "") or "").strip()
    if configured:
        return configured
    return "zh-CN" if re.search(r"[\u4e00-\u9fff]", query) else "en-US"


def _base_url(cfg) -> str:
    base = (getattr(cfg, "searxng_url", "") or "").strip().rstrip("/")
    if not base:
        return ""
    return base if base.endswith("/search") else base + "/search"


def search(a: dict, cfg):
    """返回 (items, error)。items 已归一化为 title/url/snippet/published_at。"""
    query = a.get("query")
    if not isinstance(query, str) or not query.strip():
        return [], "错误: 缺少 query"
    try:
        limit = int(a.get("max_results") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, 10))

    params = {"q": query.strip(), "format": "json"}
    language = _language(query, cfg)
    if language:
        params["language"] = language
    time_range = (a.get("time_range")
                  or getattr(cfg, "searxng_time_range", "") or "").strip()
    if time_range in VALID_TIME_RANGES:
        params["time_range"] = time_range
    engines = (a.get("engines")
               or getattr(cfg, "searxng_engines", "") or "").strip()
    if engines:
        params["engines"] = engines

    url = _base_url(cfg) + "?" + urllib.parse.urlencode(params)
    raw, error = _http_search.request_json(
        url, None, {"User-Agent": USER_AGENT, "Accept": "application/json"},
        "SearXNG", method="GET", timeout=TIMEOUT,
        error_messages={
            403: ("SearXNG 返回 403：请确认 settings.yml 中 "
                  "search.formats 包含 json"),
        })
    if error:
        return [], error

    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except (json.JSONDecodeError, TypeError):
        return [], "SearXNG 响应不是合法 JSON"

    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return [], "SearXNG 响应格式异常"

    items = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        snippet = str(item.get("content") or item.get("snippet") or "")
        items.append({
            "title": str(item.get("title") or ""),
            "url": url,
            "snippet": snippet[:400],
            "published_at": str(
                item.get("publishedDate") or item.get("published")
                or item.get("published_at") or ""),
            "engine": str(item.get("engine") or ""),
        })
        if len(items) >= limit:
            break
    if not items:
        # 无结果时带上上游引擎的故障原因，方便排查（SearXNG 自身返回 200）
        bad = data.get("unresponsive_engines") if isinstance(data, dict) else None
        if isinstance(bad, list) and bad:
            parts = []
            for entry in bad[:5]:
                if isinstance(entry, (list, tuple)) and entry:
                    parts.append(f"{entry[0]}: "
                                 f"{entry[1] if len(entry) > 1 else ''}".strip())
                elif entry:
                    parts.append(str(entry))
            if parts:
                return [], "无结果（上游引擎不可用: " + "; ".join(parts) + "）"
    return items, ""

"""Firecrawl Search 后端（默认不抓页面正文，避免额外 credit 消耗）。"""
from __future__ import annotations

import json

from . import _http_search

ENDPOINT = "https://api.firecrawl.dev/v2/search"
TIMEOUT = _http_search.TIMEOUT
MAX_RESULTS = 10
_TIME_MAP = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}


def available(cfg) -> bool:
    return bool(
        getattr(cfg, "web", True)
        and (getattr(cfg, "firecrawl_api_key", "") or "").strip())


def search(a: dict, cfg):
    """返回 (items, error)；不传 scrapeOptions。"""
    query = a.get("query")
    if not isinstance(query, str) or not query.strip():
        return [], "错误: 缺少 query"
    try:
        limit = int(a.get("max_results") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, MAX_RESULTS))
    payload = {"query": query.strip(), "limit": limit, "sources": ["web"]}
    time_range = str(a.get("time_range") or "").strip()
    if time_range in _TIME_MAP:
        payload["tbs"] = _TIME_MAP[time_range]
    key = (getattr(cfg, "firecrawl_api_key", "") or "").strip()
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {key}"}
    raw, error = _http_search.request_json(
        ENDPOINT, payload, headers, "Firecrawl", timeout=TIMEOUT,
        error_messages={
            401: "Firecrawl API Key 无效或权限不足",
            403: "Firecrawl API Key 无效或权限不足",
            429: "Firecrawl 请求过多或免费额度已用完",
        })
    if error:
        return [], error
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except (json.JSONDecodeError, TypeError):
        return [], "Firecrawl 响应不是合法 JSON"
    if not isinstance(data, dict):
        return [], "Firecrawl 响应格式异常"
    if data.get("success") is False:
        detail = _http_search.error_detail(data) or "搜索失败"
        return [], f"Firecrawl: {detail}"
    block = data.get("data")
    if isinstance(block, dict):
        results = block.get("web") or []
    elif isinstance(block, list):
        results = block
    else:
        results = []
    if not isinstance(results, list):
        return [], "Firecrawl 响应缺少 web 结果"
    items = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        items.append({
            "title": str(item.get("title") or ""),
            "url": url,
            "snippet": str(item.get("description") or item.get("snippet") or "")[:400],
            "published_at": str(
                item.get("date") or item.get("publishedDate")
                or item.get("published_at") or ""),
            "provider": "Firecrawl",
        })
        if len(items) >= limit:
            break
    return items, ""

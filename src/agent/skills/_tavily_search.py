"""Tavily 搜索后端。"""
from __future__ import annotations

import json

from . import _http_search

ENDPOINT = "https://api.tavily.com/search"
TIMEOUT = _http_search.TIMEOUT
MAX_RESULTS = 10


def available(cfg) -> bool:
    return bool(
        getattr(cfg, "web", True)
        and (getattr(cfg, "tavily_api_key", "") or "").strip())


def search(a: dict, cfg):
    """返回 (items, error)，items 归一化为 title/url/snippet/published_at。"""
    query = a.get("query")
    if not isinstance(query, str) or not query.strip():
        return [], "错误: 缺少 query"
    try:
        limit = int(a.get("max_results") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, MAX_RESULTS))
    payload = {
        "query": query.strip(),
        "search_depth": getattr(cfg, "tavily_search_depth", "basic") or "basic",
        "max_results": limit,
        "include_answer": False,
        "include_favicon": True,
        "include_usage": True,
    }
    time_range = str(a.get("time_range") or "").strip()
    if time_range in {"day", "week", "month", "year"}:
        payload["time_range"] = time_range
    key = (getattr(cfg, "tavily_api_key", "") or "").strip()
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {key}"}
    raw, error = _http_search.request_json(
        ENDPOINT, payload, headers, "Tavily", timeout=TIMEOUT,
        error_messages={
            401: "Tavily API Key 无效或权限不足",
            403: "Tavily API Key 无效或权限不足",
            429: "Tavily 请求过多或免费额度已用完",
        })
    if error:
        return [], error
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except (json.JSONDecodeError, TypeError):
        return [], "Tavily 响应不是合法 JSON"
    if not isinstance(data, dict):
        return [], "Tavily 响应格式异常"
    if data.get("error"):
        return [], f"Tavily: {_http_search.error_detail(data)}"
    results = data.get("results")
    if not isinstance(results, list):
        return [], "Tavily 响应缺少 results"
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
            "snippet": str(item.get("content") or item.get("snippet") or "")[:400],
            "published_at": str(
                item.get("published_date") or item.get("published_at")
                or item.get("publishedDate") or ""),
            "provider": "Tavily",
        })
        if len(items) >= limit:
            break
    return items, ""

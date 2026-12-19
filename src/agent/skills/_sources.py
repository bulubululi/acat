"""搜索结果线索与页面级引用来源的登记。"""
from __future__ import annotations

import re
import threading
import time
import urllib.parse

# 多个 web_read 并行执行时保护和 register_source 的编号分配
_SOURCE_LOCK = threading.RLock()

_CITATION_RE = re.compile(
    r"\[((?:[Ss]\d+)(?:\s*[,，]\s*[Ss]\d+)*)\]")


def source_list(cfg):
    sources = getattr(cfg, "_sources", None)
    if not isinstance(sources, list):
        sources = []
        cfg._sources = sources
    return sources


def _search_index(cfg):
    index = getattr(cfg, "_search_index", None)
    if not isinstance(index, dict):
        index = {}
        cfg._search_index = index
    return index


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, parts.query, ""))


def reset_sources(cfg) -> None:
    cfg._sources = []
    cfg._search_index = {}
    cfg._turn_source_ids = []
    cfg._turn_web_used = False
    cfg._turn_realtime_web = False


def remember_search_results(cfg, items) -> None:
    """记住搜索结果元数据，供 web_read 补充页面标题/发布时间。"""
    if cfg is None:
        return
    index = _search_index(cfg)
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = _normalize_url(str(item.get("url") or ""))
        if not url:
            continue
        index[url] = {
            "title": str(item.get("title") or ""),
            "published": str(
                item.get("published_at") or item.get("published")
                or item.get("publishedDate") or ""),
        }


def register_source(cfg, url: str, title: str = "", text: str = "",
                    published: str = "") -> str:
    """登记一个 web_read 读过的页面，返回稳定的 S 编号。"""
    with _SOURCE_LOCK:
        return _register_source_locked(cfg, url, title, text, published)


def _register_source_locked(cfg, url, title, text, published) -> str:
    url = _normalize_url(url)
    if not url:
        return ""
    sources = source_list(cfg)
    for source in sources:
        if source.get("url") == url:
            if title:
                source["title"] = title
            if published:
                source["published"] = published
            if text:
                source["text"] = text
            source["accessed_at"] = time.strftime("%Y-%m-%d %H:%M")
            return str(source["id"])

    meta = _search_index(cfg).get(url) or {}
    if not title:
        title = str(meta.get("title") or "")
    if not published:
        published = str(meta.get("published") or "")
    sid = f"S{len(sources) + 1}"
    sources.append({
        "id": sid,
        "url": url,
        "title": title or url,
        "published": published,
        "text": text or "",
        "accessed_at": time.strftime("%Y-%m-%d %H:%M"),
    })
    turn_ids = getattr(cfg, "_turn_source_ids", None)
    if isinstance(turn_ids, list) and sid not in turn_ids:
        turn_ids.append(sid)
    return sid


def find_source(cfg, sid: str):
    for source in source_list(cfg):
        if source.get("id") == sid:
            return source
    return None


def citation_ids(content: str):
    ids = []
    for group in _CITATION_RE.findall(content or ""):
        for number in re.findall(r"[Ss](\d+)", group):
            sid = f"S{int(number)}"
            if sid not in ids:
                ids.append(sid)
    return ids


def cited_sources(cfg, content: str):
    """返回 (已引用来源列表, 不存在的引用编号列表)。"""
    cited = []
    missing = []
    for sid in citation_ids(content):
        source = find_source(cfg, sid)
        if source is None:
            missing.append(sid)
        else:
            cited.append(source)
    return cited, missing

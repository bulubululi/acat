"""会话内 TTL 缓存：web_search / web_read 复用近期结果，减少重复请求。

缓存挂在 cfg 实例上（cfg._web_cache），会话间互不污染。
"""
from __future__ import annotations

import time

DEFAULT_TTL = 15 * 60  # 秒
_MAX_ENTRIES = 256


def _store(cfg) -> dict:
    cache = getattr(cfg, "_web_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        cfg._web_cache = cache
    return cache


def get(cfg, key: str):
    """取未过期缓存值；不存在或已过期返回 None。"""
    if cfg is None:
        return None
    now = time.time()
    cache = _store(cfg)
    entry = cache.get(key)
    if entry is None:
        return None
    expires, value = entry
    if expires <= now:
        cache.pop(key, None)
        return None
    return value


def set(cfg, key: str, value, ttl: float = DEFAULT_TTL) -> None:
    if cfg is None or ttl <= 0:
        return
    now = time.time()
    cache = _store(cfg)
    if len(cache) >= _MAX_ENTRIES:
        for expired in [k for k, (exp, _) in cache.items() if exp <= now]:
            cache.pop(expired, None)
        while len(cache) >= _MAX_ENTRIES:
            cache.pop(next(iter(cache)), None)
    cache[key] = (now + ttl, value)


def clear(cfg) -> None:
    if cfg is not None:
        _store(cfg).clear()

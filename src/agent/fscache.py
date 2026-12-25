"""按 (路径, mtime_ns, 大小) 缓存文本文件读取。

系统提示每轮都会重建，涉及的 profile.md / AGENTS.md / 技能提示 *.md 每次
都要重读；文件没变时直接复用上次内容，减少重复 IO。
"""
from __future__ import annotations

import os
import threading

_LOCK = threading.Lock()
_CACHE: dict[tuple[str, int, int], str] = {}
_MAX_ENTRIES = 64


def read_text(path: str) -> str | None:
    """读取 UTF-8 文本；文件不存在或不可读时返回 None。内容未变则复用缓存。"""
    if not path:
        return None
    abs_path = os.path.abspath(path)
    try:
        st = os.stat(abs_path)
    except OSError:
        return None
    if not os.path.isfile(abs_path):
        return None
    key = (abs_path, st.st_mtime_ns, st.st_size)
    with _LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached
    try:
        with open(abs_path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    with _LOCK:
        if len(_CACHE) >= _MAX_ENTRIES:
            _CACHE.clear()
        _CACHE[key] = text
    return text


def clear() -> None:
    """清空缓存（测试用）。"""
    with _LOCK:
        _CACHE.clear()

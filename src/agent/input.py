"""输入层辅助：/cd 目录解析与 memory.md 项目名查找。"""
from __future__ import annotations

import os

from .memory import entries


def _resolve_dir(arg: str, root: str):
    """解析 /cd 参数，返回 realpath；空参数返回 None。"""
    s = arg.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    if not s:
        return None
    path = os.path.expanduser(s)
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    return os.path.realpath(path)


def _project_dir(name: str):
    """在 ~/.Agent/memory.md 里按项目名找记录的路径；找不到返回 None。"""
    name = (name or "").strip().lower()
    if not name:
        return None
    for entry in entries():
        parts = [p.strip() for p in entry.split(":")]
        if len(parts) >= 2 and parts[0].lower() == name:
            path = os.path.expanduser(parts[1])
            if os.path.isdir(path):
                return path
    return None


def _auto_dir(text: str):
    """若整条输入是一个存在的绝对目录路径，返回其 realpath，否则 None。"""
    if "\n" in text:
        return None
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    if not s or not os.path.isabs(os.path.expanduser(s)):
        return None
    real = os.path.realpath(os.path.expanduser(s))
    return real if os.path.isdir(real) else None

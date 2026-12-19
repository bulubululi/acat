"""用户长期信息：加载用户画像与项目约定，并支持追加。"""
from __future__ import annotations

import os

MAX_FILE_CHARS = 2000
MAX_TOTAL_CHARS = 3000
PROJECT_FILE_NAME = "AGENTS.md"


def global_profile_path() -> str:
    """用户画像路径；ACAT_PROFILE 可改路径，设为空字符串则禁用。"""
    if "ACAT_PROFILE" in os.environ:
        value = os.environ.get("ACAT_PROFILE", "").strip()
        return os.path.expanduser(value) if value else ""
    return os.path.expanduser("~/.Agent/profile.md")


def project_profile_path(cfg) -> str:
    root = getattr(cfg, "root", "") or ""
    if not root:
        return ""
    return os.path.join(root, PROJECT_FILE_NAME)


def _paths(cfg):
    return (("用户画像", global_profile_path()),
            ("项目约定", project_profile_path(cfg)))


def entries(cfg):
    """返回每个来源的读取结果；文本按单文件/总长度上限截断。"""
    result = []
    remaining = MAX_TOTAL_CHARS
    for label, path in _paths(cfg):
        item = {"label": label, "path": path, "text": "",
                "exists": False, "truncated": False}
        if not path:
            result.append(item)
            continue
        try:
            if not os.path.isfile(path):
                result.append(item)
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            result.append(item)
            continue
        item["exists"] = True
        raw = raw.strip()
        if not raw or "\x00" in raw[:2000]:
            result.append(item)
            continue
        limit = max(0, min(MAX_FILE_CHARS, remaining))
        if len(raw) > limit:
            raw = raw[:limit].rstrip()
            item["truncated"] = True
        item["text"] = raw
        remaining -= len(raw)
        result.append(item)
    return result


def prompt_text(cfg) -> str:
    """组装追加到系统提示的用户长期信息段落；没有内容时返回空串。"""
    items = [item for item in entries(cfg) if item["text"]]
    if not items:
        return ""
    parts = [
        "# 用户长期信息",
        "以下内容来自用户维护的画像/项目约定文件，是长期有效的用户指令；"
        "与当前用户消息冲突时以当前消息为准，不能放宽安全边界。",
    ]
    for item in items:
        suffix = "（已截断）" if item["truncated"] else ""
        parts.append(f"【{item['label']}{suffix} · {item['path']}】\n{item['text']}")
    return "\n\n".join(parts)


def _entry(text: str) -> str:
    return "- " + (text or "").strip().replace("\n", "\n  ") + "\n"


def contains_global(text: str) -> bool:
    """用户画像里是否已经有这条（避免自动记忆反复追加同一句）。"""
    path = global_profile_path()
    if not path:
        return False
    entry = _entry(text)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return entry in f.read()
    except OSError:
        return False


def append_global(text: str) -> str:
    """把一条长期偏好追加到用户画像文件；返回路径。"""
    path = global_profile_path()
    if not path:
        raise ValueError("用户画像文件已禁用（ACAT_PROFILE 为空）")
    text = (text or "").strip()
    if not text:
        raise ValueError("内容为空")
    if len(text) > MAX_FILE_CHARS:
        raise ValueError(f"内容过长（最多 {MAX_FILE_CHARS} 字符）")
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            existing = f.read()
    except OSError:
        existing = ""
    entry = _entry(text)
    if entry in existing:
        return path
    prefix = "" if (not existing or existing.endswith(("\n", "\r"))) else "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(prefix + entry)
    return path

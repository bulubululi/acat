"""技能注册表。

工具型技能：本目录下模块名不以 ``_`` 开头的 .py 文件，需要导出
``TOOL``（OpenAI function schema）和 ``run(args, cfg) -> str``；
可选导出 ``available(cfg) -> bool`` 和 ``PROMPT``。

提示型技能：``prompts/*.md``（文件名不以 ``_`` 或 ``.`` 开头），
内容会追加到系统提示，不需要写代码。
"""
from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PROMPTS_DIR = _HERE / "prompts"


def _tool_name(module) -> str:
    tool = getattr(module, "TOOL", None)
    function = tool.get("function") if isinstance(tool, dict) else None
    name = function.get("name") if isinstance(function, dict) else None
    if not isinstance(name, str) or not name:
        raise RuntimeError(f"技能 {module.__name__} 缺少合法的 TOOL.function.name")
    if not callable(getattr(module, "run", None)):
        raise RuntimeError(f"技能 {module.__name__} 缺少 run(args, cfg)")
    return name


def _load_modules():
    modules = []
    names = set()
    for info in sorted(pkgutil.iter_modules([str(_HERE)]), key=lambda item: item.name):
        if info.name.startswith("_") or info.name == "prompts":
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        name = _tool_name(module)
        if name in names:
            raise RuntimeError(f"技能工具名重复: {name}")
        names.add(name)
        modules.append(module)
    return modules


SKILL_MODULES = _load_modules()
_TOOL_NAMES = {_tool_name(module): module for module in SKILL_MODULES}

# 按需工具：始终带上的技能 + 由用户当前请求触发的技能组。
ALWAYS_ON_SKILLS = frozenset({"remember", "learn", "save_skill",
                              "web_search", "web_read", "search_tool_log"})
_SKILL_GROUPS = {
    "web": ("web_search", "web_read", "context7_search"),
    "browser": ("browser_check",),
    "ssh": ("ssh_exec",),
    "vision": ("view_image",),
}
_GROUP_TRIGGERS = {
    "web": (
        "http://", "https://", "www.", "url", "网址", "链接",
        "搜索", "搜一下", "搜下", "帮我搜", "查一下", "查查", "查一查", "查询",
        "百度一下", "联网", "上网", "网页", "网站", "最新", "最近", "近期",
        "动态", "近况", "消息", "进展", "热点", "实时", "今日", "今天",
        "现状", "怎么了", "什么情况", "是谁",
        "新闻", "资料", "出处", "来源", "新特性", "新功能", "官方",
        "官方文档", "教程", "博客",
        "了解", "介绍", "科普", "百科", "是什么", "什么是", "讲讲", "说说",
        "search", "web", "browse", "latest", "recent", "today", "news",
        "update", "documentation",
        "docs", "release", "changelog", "release notes", "website", "online",
        "google", "stackoverflow", "what's new", "whats new",
        "what is", "who is", "tell me about",
    ),
    "browser": (
        "browser_check", "浏览器", "无头", "headless", "chrome", "localhost",
        "127.0.0.1", "0.0.0.0", "dump-dom", "puppeteer", "playwright",
        "devtools", "console 报错",
    ),
    "ssh": ("ssh", "远程主机", "远程服务器", "远程机器", "远程登录", "远程"),
    "vision": (
        "view_image", "图片", "截图", "图像", "照片", "看图", "识别图",
        "image", "png", "jpg", "jpeg", "screenshot", "webp", "gif",
    ),
}


def _active_skill_set(cfg):
    """None 表示不启用按需裁剪（所有可用技能都暴露）。"""
    active = getattr(cfg, "_active_skills", None)
    return active if isinstance(active, set) else None


def reset_active_skills(cfg) -> None:
    cfg._active_skills = set(ALWAYS_ON_SKILLS)


def activate_skills(cfg, text: str) -> bool:
    """根据当前请求文本启用相关技能组；返回启用集合是否变化。"""
    active = _active_skill_set(cfg)
    if active is None:
        return False
    lowered = (text or "").lower()
    changed = False
    for group, triggers in _GROUP_TRIGGERS.items():
        if any(trigger in lowered for trigger in triggers):
            for name in _SKILL_GROUPS[group]:
                if name not in active:
                    active.add(name)
                    changed = True
    for name in _TOOL_NAMES:
        if name.lower() in lowered and name not in active:
            active.add(name)
            changed = True
    return changed


def activate_skills_from_messages(cfg, messages) -> bool:
    """扫描已加载会话里的用户文本和工具调用，补回相关技能。"""
    from ..llm import REMINDER_MARK  # 延迟导入，避免 llm→tools→skills 循环
    changed = False
    for message in messages:
        content = message.get("content")
        is_reminder = (message.get("role") == "user"
                       and isinstance(content, str)
                       and content.startswith(REMINDER_MARK))
        if (message.get("role") in ("user", "assistant")
                and isinstance(content, str) and not is_reminder):
            changed = activate_skills(cfg, content) or changed
        active = _active_skill_set(cfg)
        if active is None:
            continue
        for call in message.get("tool_calls") or []:
            name = (call.get("function") or {}).get("name")
            if name in _TOOL_NAMES and name not in active:
                active.add(name)
                changed = True
    return changed


def _available(module, cfg) -> bool:
    check = getattr(module, "available", None)
    if check is None:
        return True
    try:
        return bool(check(cfg))
    except Exception:
        return False


def all_skill_specs():
    return [module.TOOL for module in _TOOL_NAMES.values()]


def skill_specs(cfg):
    return [module.TOOL for module in _TOOL_NAMES.values()
            if _available(module, cfg)]


def run_skill(name: str, args: dict, cfg):
    """执行技能；工具名不存在时返回 None。"""
    module = _TOOL_NAMES.get(name)
    if module is None:
        return None
    if not _available(module, cfg):
        return f"错误: 技能未启用: {name}"
    return module.run(args, cfg)


def prompt_text(cfg) -> str:
    parts = []
    active = _active_skill_set(cfg)
    for name, module in _TOOL_NAMES.items():
        if active is not None and name not in active:
            continue
        prompt = getattr(module, "PROMPT", "")
        if prompt and _available(module, cfg):
            parts.append(f"【技能 {name}】\n{prompt.strip()}")
    if _PROMPTS_DIR.is_dir():
        from ..fscache import read_text
        for path in sorted(_PROMPTS_DIR.glob("*.md")):
            if path.name.startswith(("_", ".")):
                continue
            text = (read_text(str(path)) or "").strip()
            if text:
                parts.append(f"【技能 {path.stem}】\n{text}")
    return "\n\n".join(parts)

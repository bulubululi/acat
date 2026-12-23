"""踩坑库技能：把纠错、环境坑、参数禁忌写入 lessons.jsonl。"""
from __future__ import annotations

from ..memory import (
    append_lesson,
    append_project_lesson,
    decay_lessons,
    discard_lesson,
    lessons_path,
    list_lessons,
    promote_lesson,
)

TOOL = {
    "type": "function",
    "function": {
        "name": "learn",
        "description": "把一条踩坑经验（纠错、环境坑、参数禁忌、SOP）写入 lessons.jsonl，按当前项目/关键词自动召回",
        "parameters": {
            "type": "object",
            "properties": {
                "rule": {"type": "string",
                         "description": "一条可执行的规则，如“改完 schema 后必须先跑 migrate dry-run”"},
                "scope": {"type": "string",
                          "description": "适用范围：项目路径（如 repo:/path/to/proj）或 global；留空默认 global。repo: 开头的经验写入项目 AGENTS.md，不进 lessons.jsonl"},
                "trigger": {"type": "array", "items": {"type": "string"},
                            "description": "触发关键词，如 [\"schema\", \"migration\"]"},
            },
            "required": ["rule"],
        },
    },
}

PROMPT = (
    "发现值得沉淀的踩坑经验时（用户纠错、排障闭环、隐性环境事实），"
    "调用 learn 写入一条简洁可执行的规则；同类规则不要重复写。"
    "不要保存 API key/token 等敏感信息，不要保存一次性任务细节。"
)


def available(cfg) -> bool:
    return bool(lessons_path())


def run(a: dict, cfg) -> str:
    rule = a.get("rule")
    if not isinstance(rule, str) or not rule.strip():
        return "错误: rule 必须是非空字符串"
    scope = str(a.get("scope") or "").strip() or "global"
    trigger = a.get("trigger")
    if not isinstance(trigger, list):
        trigger = []
    trigger = [str(t).strip() for t in trigger if str(t).strip()][:8]
    if scope.startswith("repo:"):
        root = scope[len("repo:"):].strip()
        if not root:
            return "错误: repo: 后必须跟项目路径"
        if append_project_lesson(root, rule):
            return f"已写入项目 AGENTS.md: {rule[:120]}"
        return f"写入项目 AGENTS.md 失败（路径不存在或不可写）: {root}"
    try:
        status = append_lesson(rule, scope=scope, trigger=trigger)
    except (OSError, ValueError) as e:
        return f"写入失败: {e}"
    if status == "duplicate":
        return f"踩坑库已有同类规则，无需重复保存: {rule[:120]}"
    if status == "skipped_secret":
        return f"规则含疑似密钥/token，已跳过不入库: {rule[:120]}"
    return f"已写入踩坑库: {rule[:120]}"


def learn_cli(a: dict, cfg) -> str:
    """/lessons 命令后端：列出 candidate、promote、discard、decay。"""
    action = a.get("action", "list")
    lesson_id = a.get("id", "")
    if action == "list":
        items = list_lessons("candidate")
        if not items:
            return "没有待确认的经验"
        lines = ["待确认经验:"]
        for item in items:
            lines.append(f"  {item['id']}: {item['rule'][:60]}")
        return "\n".join(lines)
    if action == "promote":
        result = promote_lesson(lesson_id)
        return {"promoted": "已转正", "duplicate": "与已有规则重复，已标记",
                "skipped_secret": "含密钥，跳过", "not_found": "未找到",
                "already_active": "已是 active"}.get(result, result)
    if action == "discard":
        result = discard_lesson(lesson_id)
        return {"deleted": "已删除", "not_found": "未找到"}.get(result, result)
    if action == "decay":
        n = decay_lessons()
        return f"删除了 {n} 条过期经验"
    return f"未知操作: {action}"
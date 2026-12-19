"""用户技能库：把跑通的流程整理保存为可召回的技能文件。"""
from __future__ import annotations

from ..memory import delete_skill, list_skills, save_skill, skills_dir

TOOL = {
    "type": "function",
    "function": {
        "name": "save_skill",
        "description": "把用户要求保存的流程/操作整理成技能写入 ~/.Agent/skills/，"
                       "之后按触发关键词自动召回。action=save 保存，list 列出，delete 删除",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["save", "list", "delete"],
                           "description": "操作类型，默认 save"},
                "name": {"type": "string",
                         "description": "技能名，如 deploy-webapp"},
                "body": {"type": "string",
                         "description": "整理好的流程内容（步骤、命令、注意事项）"},
                "trigger": {"type": "array", "items": {"type": "string"},
                            "description": "触发关键词，如 [\"部署\", \"deploy\"]"},
            },
            "required": ["action"],
        },
    },
}

PROMPT = (
    "用户说“把某个流程保存为技能/技能库”时，先整理成结构化流程"
    "（步骤、命令、注意事项），再调用 save_skill 保存；"
    "触发关键词要覆盖用户可能说法。不要保存一次性任务细节。"
)


def available(cfg) -> bool:
    return bool(skills_dir())


def run(a: dict, cfg) -> str:
    action = a.get("action", "save")
    if action == "list":
        items = list_skills()
        if not items:
            return "技能库为空"
        lines = ["技能库:"]
        for path, meta, _body in items:
            state = "" if meta.get("enabled", True) else "（已停用）"
            lines.append(f"  {meta.get('name')}: "
                         f"{'、'.join(meta.get('trigger') or []) or '（无触发词）'}{state}")
        return "\n".join(lines)
    if action == "delete":
        name = str(a.get("name") or "").strip()
        if not name:
            return "错误: delete 需要 name"
        if delete_skill(name):
            return f"已删除技能: {name}"
        return f"未找到技能: {name}"
    name = str(a.get("name") or "").strip()
    body = a.get("body")
    if not isinstance(body, str) or not body.strip():
        return "错误: save 需要非空 body"
    trigger = a.get("trigger")
    if not isinstance(trigger, list):
        trigger = []
    trigger = [str(t).strip() for t in trigger if str(t).strip()][:8]
    try:
        path = save_skill(name or body[:20], body, trigger=trigger)
    except (OSError, ValueError) as e:
        return f"保存失败: {e}"
    return f"已保存技能: {name or body[:20]}（{path}）"

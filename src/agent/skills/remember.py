"""用户画像技能：把用户明确要求长期记住的偏好写入用户画像。"""
from __future__ import annotations

from ..profile import append_global, contains_global, global_profile_path

TOOL = {
    "type": "function",
    "function": {
        "name": "remember",
        "description": "把用户明确要求长期记住的偏好/习惯写入用户画像（始终生效）",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "一条简洁、独立成立的长期事实，如“回答用中文，先给结论”"},
            },
            "required": ["text"],
        },
    },
}

PROMPT = (
    "用户明确要求长期记住偏好、习惯或环境配置（说写入用户配置）时，"
    "调用 remember 保存一条简洁事实到用户画像（始终生效）。"
    "不要保存一次性任务细节、临时上下文或猜测；普通问题直接回答，不要主动调用 remember。"
)


def available(cfg) -> bool:
    return bool(global_profile_path())


def run(a: dict, cfg) -> str:
    text = a.get("text")
    if not isinstance(text, str) or not text.strip():
        return "错误: text 必须是非空字符串"
    text = text.strip()
    if contains_global(text):
        return f"用户画像中已有这条，无需重复保存: {text[:200]}"
    try:
        path = append_global(text)
    except (OSError, ValueError) as e:
        return f"记住失败: {e}"
    return f"已写入用户画像: {text[:200]}（{path}）"

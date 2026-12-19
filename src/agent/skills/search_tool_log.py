"""工具输出检索技能：从被截断工具输出的完整索引里按关键词取回片段。"""
from __future__ import annotations

from .. import tool_index

TOOL = {
    "type": "function",
    "function": {
        "name": "search_tool_log",
        "description": (
            "在已索引的完整工具输出里按关键词检索，返回匹配片段（带日志路径与"
            "行号）。read_file/grep/run_shell 等输出被截断时，用它取回被省略"
            "的细节，不要整读日志文件"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "关键词或错误信息，如 \"cache miss\"；多个词用空格分隔"},
                "limit": {"type": "integer",
                          "description": "最多返回多少条片段，默认 5，上限 20"},
                "path": {"type": "string",
                         "description": "只在这些日志路径里检索（子串匹配），可选"},
            },
            "required": ["query"],
        },
    },
}

PROMPT = (
    "看到工具输出里的“完整原文已索引”提示、或需要从之前被截断的大输出里找"
    "具体内容时，调用 search_tool_log 按关键词取回片段，不要用 read_file 整读"
    "日志文件。query 用精确的标识符或错误关键词。"
)


def available(cfg) -> bool:
    return hasattr(cfg, "temp_root")


def run(a: dict, cfg) -> str:
    query = a.get("query")
    if not isinstance(query, str) or not query.strip():
        return "错误: query 必须是非空字符串，如 \"cache miss\" 或报错关键词"
    query = query.strip()
    try:
        limit = int(a.get("limit") or tool_index.DEFAULT_LIMIT)
    except (TypeError, ValueError):
        limit = tool_index.DEFAULT_LIMIT
    limit = max(1, min(limit, tool_index.MAX_LIMIT))
    path_filter = a.get("path")
    if not isinstance(path_filter, str):
        path_filter = ""
    try:
        results, total = tool_index.search(
            cfg, query, limit=limit, path_filter=path_filter.strip())
    except Exception as e:
        return f"检索工具输出索引失败: {e}"
    if not results:
        return (f"工具输出索引中没有匹配 \"{query}\" 的内容。"
                "可能这段输出未被截断，或关键词不准确；可换一个更短的关键词再试")
    lines = [f"工具输出索引中 {total} 条匹配 \"{query}\""
             f"（显示前 {len(results)} 条）:"]
    for item in results:
        lines.append(
            f"- {item['path']} (行 {item['line']}, {item['tool']}, "
            f"{item['created']}): {item['snippet']}")
    return "\n".join(lines)

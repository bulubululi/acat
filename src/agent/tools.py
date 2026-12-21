"""工具定义与实现：文件读写、目录列举、正则搜索与 shell 执行。"""
from __future__ import annotations

import atexit
import difflib
import fnmatch
import glob as glob_module
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time

try:
    import termios
except ImportError:  # Windows 等没有 termios 的平台
    termios = None

from . import tool_index
from .skills import all_skill_specs, run_skill, skill_specs
from .skills._sources import reset_sources
from .tools_fs import (
    DEFAULT_CAP_KEEP,
    MAX_BATCH_EDITS,
    _as_bool,
    _as_int,
    _atomic_write,
    _cap,
    _clear_edit_history,
    _clip_line,
    _dir_entries,
    _display_path,
    _edit_file,
    _edit_history,
    _edit_items,
    _edit_key,
    _file_signature,
    _file_state_error,
    _file_states,
    _fsync_directory,
    _list_dir,
    _match_line_numbers,
    _mismatch_hint,
    _missing_path_error,
    _oob_error,
    _path,
    _path_error,
    _read_file,
    _record_read_state,
    _remember_edit,
    _remember_file_state,
    _remember_read,
    _write_file,
    safe_path,
)
from .tools_shell import (
    DEFAULT_SHELL_YIELD_MS,
    LIVE_LINE_MAX,
    LIVE_PREVIEW_MAX,
    MAX_SHELL_SESSIONS,
    _cleanup_shell_sessions,
    _cwd_hint,
    _new_shell_log,
    _read_log_all,
    _read_log_delta,
    _register_shell_session,
    _reject_dangerous,
    _reject_interactive,
    _resolve_yield_ms,
    _rm_dangerous_target,
    _run_shell,
    _run_shell_common,
    _run_shell_live,
    _run_shell_session,
    _run_shell_terminal,
    _shell_background_result,
    _shell_session,
    _shell_session_message,
    _shell_sessions,
    _signal_process_group,
    _spawn_shell,
    _tail_text,
    _terminate_shell_process,
    _tty_available,
    _wait_live,
    running_shell_count,
)

GREP_MAX_MATCHES = 50
GREP_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache",
}
DUPLICATE_LIMIT = 3
LOOP_WINDOW = 12
BLOCKED_PREFIX = "错误: 重复调用已被拦截"
GLOB_MAX_MATCHES = 200
GREP_TIME_LIMIT = 12
GLOB_TIME_LIMIT = 12
ERROR_PREFIXES = (
    "错误", "工具执行失败", "读取失败", "写入失败", "启动命令失败",
    "命令超时", "未知工具",
)

BASE_TOOLS = [
    {"type": "function", "function": {
        "name": "list_dir", "description": "列出目录内容",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "相对路径, 默认 ."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "read_file", "description": "读取文本文件内容, 可分段读取",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "文件路径"},
            "offset": {"type": "integer", "description": "起始行号(从 1 开始), 默认 1"},
            "limit": {"type": "integer", "description": "最多读取行数, 上限 200, 默认 200"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "grep",
        "description": "用正则搜索文件内容, 返回 文件:行号:内容; 默认最多返回 50 条匹配; context 可为匹配行附加上下文",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Python 正则表达式"},
            "path": {"type": "string", "description": "搜索的目录或文件, 默认 ."},
            "include": {"type": "string", "description": "只搜索文件名匹配该通配符的文件, 如 *.py"},
            "ignore_case": {"type": "boolean", "description": "是否忽略大小写, 默认 false"},
            "context": {"type": "integer",
                        "description": "匹配行前后各显示 N 行上下文, 默认 0"}},
            "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "glob",
        "description": "按通配符查找文件/目录, 支持 ** 递归; 跳过常见依赖目录和符号链接",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string",
                        "description": "通配符, 如 **/*.py 或 src/**/*.tsx"},
            "path": {"type": "string",
                     "description": "起始目录, 默认 ."}},
            "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "写入(覆盖)文件; 新建文件直接写, 覆盖已有文件前需要先 read_file",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "修改已有文件: 精确替换 old_string; 可用 edits 数组一次提交多处修改(全部校验成功才写入); 修改前需 read_file",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "文件路径"},
            "old_string": {"type": "string",
                           "description": "单处编辑的原文(必须与文件内容完全一致); 与 edits 互斥"},
            "new_string": {"type": "string",
                           "description": "替换后的内容, 可以为空表示删除"},
            "replace_all": {"type": "boolean",
                            "description": "是否替换全部匹配项, 默认 false; 也是 edits 的默认值"},
            "edits": {"type": "array",
                      "description": "批量编辑, 按顺序全部校验成功后一次写入; 与 old_string/new_string 互斥",
                      "items": {"type": "object", "properties": {
                          "old_string": {"type": "string"},
                          "new_string": {"type": "string"},
                          "replace_all": {"type": "boolean"}},
                          "required": ["old_string", "new_string"]}}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "run_shell",
        "description": "在项目目录执行 shell 命令；默认最多等 yield_ms，未结束会自动转后台并返回 session_id；tty=true 或检测到交互命令时把终端交给命令交互，输出不返回给模型",
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"},
            "yield_ms": {"type": "integer",
                         "description": "等待多少毫秒后自动转后台；默认使用 --shell-yield-ms（10000）"},
            "background": {"type": "boolean",
                           "description": "立即转后台（等同 yield_ms=0）"},
            "tty": {"type": "boolean",
                    "description": "把当前终端交给命令交互，适合 vim/less/gh auth/ssh 等"}},
            "required": ["cmd"]}}},
    {"type": "function", "function": {
        "name": "shell_session",
        "description": "管理 run_shell 自动转入后台的会话：list 查看、poll 取新输出、kill 停止",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "poll", "kill"],
                       "description": "操作类型"},
            "session_id": {"type": "string",
                           "description": "poll/kill 需要，形如 sh1"},
            "wait_seconds": {"type": "integer",
                             "description": "poll 时最多等待多少秒直到有新输出或进程结束, 默认 30, 最大 120"}},
            "required": ["action"]}}},
]

_ALL_SKILL_SPECS = all_skill_specs()
_BASE_TOOL_NAMES = {tool["function"]["name"] for tool in BASE_TOOLS}
for _skill_tool in _ALL_SKILL_SPECS:
    _name = _skill_tool["function"]["name"]
    if _name in _BASE_TOOL_NAMES:
        raise RuntimeError(f"技能工具名与内置工具冲突: {_name}")
TOOLS = BASE_TOOLS + _ALL_SKILL_SPECS

# 小模型常见的参数别名；只在标准参数缺失时补齐，避免多花一步重试。
_PATH_ALIASES = ("file", "file_path", "filepath", "filename", "file_name")
_ARG_ALIASES = {
    "read_file": {name: "path" for name in _PATH_ALIASES},
    "write_file": {name: "path" for name in _PATH_ALIASES},
    "edit_file": {
        **{name: "path" for name in _PATH_ALIASES},
        "old": "old_string", "old_str": "old_string", "original": "old_string",
        "new": "new_string", "new_str": "new_string",
        "replacement": "new_string", "replaceAll": "replace_all",
        "changes": "edits", "replacements": "edits",
    },
    "grep": {
        "file_path": "path", "dir": "path", "directory": "path",
        "regex": "pattern", "query": "pattern", "keyword": "pattern",
        "case_insensitive": "ignore_case", "ignorecase": "ignore_case",
    },
    "list_dir": {"dir": "path", "directory": "path", "file_path": "path"},
    "run_shell": {"command": "cmd", "shell": "cmd", "cmdline": "cmd",
                  "bg": "background", "detach": "background",
                  "interactive": "tty", "terminal": "tty",
                  "yield": "yield_ms"},
    "shell_session": {"id": "session_id", "session": "session_id"},
    "remember": {"content": "text", "value": "text", "memory": "text",
                 "kind": "scope", "type": "scope"},
}


def _normalize_args(name: str, args):
    """把常见别名改成标准参数名；未命中的参数原样保留。"""
    if not isinstance(args, dict):
        return args
    aliases = _ARG_ALIASES.get(name)
    if not aliases:
        return args
    normalized = dict(args)
    for alias, target in aliases.items():
        if alias not in normalized:
            continue
        if target in normalized and normalized[target] not in (None, ""):
            continue
        normalized[target] = normalized.pop(alias)
    return normalized


def tool_specs(cfg):
    """当前配置下实际发送给模型的工具列表（可只暴露按需启用的技能）。"""
    skills = skill_specs(cfg)
    active = getattr(cfg, "_active_skills", None)
    if isinstance(active, (set, frozenset)):
        skills = [spec for spec in skills
                  if spec["function"]["name"] in active]
    specs = BASE_TOOLS + skills
    allowlist = getattr(cfg, "_tool_allowlist", None)
    if isinstance(allowlist, (set, frozenset)):
        specs = [spec for spec in specs
                 if spec["function"]["name"] in allowlist]
    return specs



def is_error_result(text: str) -> bool:
    """按现有工具的返回约定判断一次工具执行是否失败。"""
    text = text or ""
    if text.startswith(ERROR_PREFIXES):
        return True
    if text.startswith("exit="):
        code = text[5:].split(None, 1)[0] if len(text) > 5 else ""
        return code not in ("0", "")
    return False



def is_blocked_result(text: str) -> bool:
    """判断工具结果是否属于"重复调用保护"的拦截，而非本次真的执行失败。"""
    text = text or ""
    return (text.startswith(BLOCKED_PREFIX)
            or text.startswith("错误: 检测到连续重复调用")
            or text.startswith("错误: 检测到循环调用"))


def _iter_search_files(start: str, include: str, deadline=None):
    if os.path.isfile(start):
        yield start
        return
    for dirpath, dirnames, filenames in os.walk(start, followlinks=False):
        if deadline is not None and time.monotonic() > deadline:
            return
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in GREP_SKIP_DIRS
            and not os.path.islink(os.path.join(dirpath, name))
        )
        for filename in sorted(filenames):
            if deadline is not None and time.monotonic() > deadline:
                return
            if include and not fnmatch.fnmatch(filename, include):
                continue
            full = os.path.join(dirpath, filename)
            if os.path.islink(full):
                continue
            yield full


def _grep(a: dict, cfg) -> str:
    pattern = a.get("pattern")
    if not isinstance(pattern, str) or pattern == "":
        return "错误: pattern 必须是非空字符串"
    flags = re.IGNORECASE if _as_bool(a.get("ignore_case")) else 0
    try:
        regex = re.compile(pattern, flags)
    except re.error as e:
        return f"错误: 正则表达式无效: {e}"
    rel = a.get("path", ".")
    p = _path(cfg, rel)
    if not os.path.exists(p):
        return _path_error("路径不存在", rel, p, cfg)
    include = a.get("include") or ""
    if not isinstance(include, str):
        include = str(include)
    include = include.strip()
    context = min(_as_int(a.get("context"), 0, 0), 10)

    matches = 0
    truncated = False
    timed_out = False
    deadline = time.monotonic() + GREP_TIME_LIMIT
    lines_out = []
    for full in _iter_search_files(p, include, deadline):
        try:
            if os.path.getsize(full) > 2 * 1024 * 1024:
                continue
            with open(full, "rb") as f:
                if b"\x00" in f.read(8192):
                    continue
                f.seek(0)
                file_lines = [raw.decode("utf-8", "replace").rstrip("\r\n")
                              for raw in f]
        except OSError:
            continue
        shown_path = _display_path(full, cfg)
        if context == 0:
            for lineno, line in enumerate(file_lines, 1):
                if not regex.search(line):
                    continue
                if len(line) > 300:
                    line = line[:297] + "..."
                lines_out.append(f"{shown_path}:{lineno}:{line}")
                matches += 1
                if matches >= GREP_MAX_MATCHES:
                    truncated = True
                    break
            if truncated:
                break
            continue

        match_idxs = [index for index, line in enumerate(file_lines)
                      if regex.search(line)]
        if not match_idxs:
            continue
        remaining = GREP_MAX_MATCHES - matches
        if len(match_idxs) > remaining:
            match_idxs = match_idxs[:remaining]
            truncated = True
        selected = set(match_idxs)
        ranges = []
        for index in match_idxs:
            start = max(0, index - context)
            end = min(len(file_lines) - 1, index + context)
            if ranges and start <= ranges[-1][1] + 1:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
            else:
                ranges.append((start, end))
        for start, end in ranges:
            if lines_out:
                lines_out.append("--")
            for line_index in range(start, end + 1):
                line = file_lines[line_index]
                if len(line) > 300:
                    line = line[:297] + "..."
                sep = ":" if line_index in selected else "-"
                lines_out.append(
                    f"{shown_path}{sep}{line_index + 1}{sep}{line}")
        matches += len(match_idxs)
        if truncated or matches >= GREP_MAX_MATCHES:
            truncated = True
            break
    if time.monotonic() > deadline:
        # 扫描目录过大时主动停止，避免把 acat 卡在 os.walk 上。
        timed_out = True
    if not lines_out:
        if timed_out:
            return (f"无匹配结果（已达到 {GREP_TIME_LIMIT} 秒搜索上限，"
                    "结果可能不完整；请缩小 path 或使用 include）")
        return "无匹配结果"
    if context > 0:
        lines_out.insert(
            0, "（上下文模式: 匹配行 文件:行:内容；上下文行 文件-行-内容）")
    out = "\n".join(lines_out)
    if truncated:
        out += (f"\n... 已达到 {GREP_MAX_MATCHES} 条匹配上限, "
                "请用更精确的 pattern 或缩小 path")
    if timed_out:
        out += (f"\n... 已达到 {GREP_TIME_LIMIT} 秒搜索上限，结果可能不完整；"
                "请缩小 path 或使用 include")
    return _cap(out, cfg.max_output, cfg, "grep")


def _glob_pattern_segments(pattern: str):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return [part for part in pattern.split("/") if part]


def _glob_match(parts, pattern_parts):
    if not pattern_parts:
        return not parts
    if pattern_parts[0] == "**":
        if _glob_match(parts, pattern_parts[1:]):
            return True
        return bool(parts) and _glob_match(parts[1:], pattern_parts)
    if not parts:
        return False
    return (fnmatch.fnmatchcase(parts[0], pattern_parts[0])
            and _glob_match(parts[1:], pattern_parts[1:]))


def _iter_globstar_paths(base: str, deadline):
    """自己遍历 ** 模式，能在超大目录中按时间上限中断。"""
    stack = [base]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if time.monotonic() > deadline:
                        return
                    try:
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if entry.name in GREP_SKIP_DIRS:
                            continue
                        stack.append(entry.path)
                    yield entry.path
        except OSError:
            continue


def _glob(a: dict, cfg) -> str:
    pattern = a.get("pattern")
    if not isinstance(pattern, str) or not pattern.strip():
        return "错误: pattern 必须是非空字符串"
    pattern = pattern.strip()
    rel = a.get("path", ".")
    base = _path(cfg, rel)
    if not os.path.exists(base):
        return _path_error("路径不存在", rel, base, cfg)
    deadline = time.monotonic() + GLOB_TIME_LIMIT
    globstar = "**" in pattern
    pattern_parts = _glob_pattern_segments(pattern)
    if os.path.isfile(base):
        candidates = [base]
        globstar = False
    elif globstar:
        if pattern.startswith("/") or ".." in pattern.split("/"):
            return "无匹配文件"
        try:
            candidates = _iter_globstar_paths(base, deadline)
        except (OSError, ValueError) as e:
            return f"搜索失败: {e}"
    else:
        try:
            candidates = glob_module.iglob(
                os.path.join(base, pattern), recursive=True)
        except (OSError, ValueError) as e:
            return f"搜索失败: {e}"
    results = []
    seen = set()
    timed_out = False
    for raw in candidates:
        if time.monotonic() > deadline:
            timed_out = True
            break
        try:
            raw = os.path.abspath(raw)
            if globstar:
                rel_for_match = os.path.relpath(raw, base).replace(
                    os.sep, "/")
                if not _glob_match(rel_for_match.split("/"), pattern_parts):
                    continue
            if os.path.islink(raw):
                continue
            p = os.path.abspath(raw)
        except (ValueError, OSError):
            continue
        if p in seen:
            continue
        relpath = _display_path(p, cfg)
        parts = relpath.replace("\\", "/").split("/")
        if any(part in GREP_SKIP_DIRS for part in parts):
            continue
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            continue
        shown = relpath + ("/" if os.path.isdir(p) else "")
        results.append((mtime, shown))
        seen.add(p)
        if len(results) >= GLOB_MAX_MATCHES:
            break
    if time.monotonic() > deadline:
        timed_out = True
    if not results:
        if timed_out:
            return (f"无匹配文件（已达到 {GLOB_TIME_LIMIT} 秒搜索上限，"
                    "结果可能不完整；请缩小 pattern 或 path）")
        return "无匹配文件"
    results.sort(key=lambda item: (-item[0], item[1]))
    lines = [f"匹配 {len(results)} 个路径（按修改时间新到旧）:"]
    lines.extend(shown for _, shown in results)
    if len(results) >= GLOB_MAX_MATCHES:
        lines.append(f"... 已达到 {GLOB_MAX_MATCHES} 条上限, 请缩小 pattern 或 path")
    if timed_out:
        lines.append(f"... 已达到 {GLOB_TIME_LIMIT} 秒搜索上限，结果可能不完整；"
                     "请缩小 pattern 或 path")
    return _cap("\n".join(lines), cfg.max_output, cfg, "glob")




_HANDLERS = {
    "list_dir": _list_dir,
    "read_file": _read_file,
    "grep": _grep,
    "glob": _glob,
    "write_file": _write_file,
    "edit_file": _edit_file,
    "run_shell": _run_shell_live,
    "shell_session": _shell_session,
}


def _call_key(name: str, args: dict):
    try:
        payload = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        payload = repr(args)
    return name, hashlib.sha256(payload.encode("utf-8", "replace")).hexdigest()


def reset_tool_guard(cfg) -> None:
    cfg._tool_guard = None
    cfg._loop_window = []


def reset_conversation_state(cfg) -> None:
    """开始/切换会话时清掉只对上一段对话有效的工具状态。"""
    cfg._last_read_path = None
    cfg._edit_history = None
    cfg._file_states = {}
    cfg._tool_guard = None
    cfg._loop_window = []
    reset_sources(cfg)


def _loop_error(cfg, key, name: str):
    """检测连续重复调用或 A→B→A→B 式循环；返回错误文案或 None。"""
    window = getattr(cfg, "_loop_window", None)
    if not isinstance(window, list) or len(window) < 2:
        return None
    if window[-1][0] == key and window[-2][0] == key:
        return (f"错误: 检测到连续重复调用 {name}（相同参数已执行 2 次），已跳过。"
                "请换一种方法，或停下来问用户。")
    if len(window) >= 3:
        first, second = window[-3], window[-2]
        if (first[0] != second[0] and window[-1][0] == first[0]
                and key == second[0]):
            return (f"错误: 检测到循环调用 "
                    f"{first[1]} → {second[1]} → {first[1]} → {name}，已跳过。"
                    "请换策略或停下来问用户。")
    return None


def _remember_call(cfg, key, name: str) -> None:
    window = getattr(cfg, "_loop_window", None)
    if not isinstance(window, list):
        window = []
        cfg._loop_window = window
    window.append((key, name))
    if len(window) > LOOP_WINDOW:
        del window[:-LOOP_WINDOW]


def _unknown_tool(name: str, cfg) -> str:
    names = [tool["function"]["name"] for tool in tool_specs(cfg)]
    try:
        close = difflib.get_close_matches(name, names, n=1, cutoff=0.6)
    except Exception:
        close = []
    text = f"未知工具: {name}"
    if close:
        text += f"。是否想调用 {close[0]}？"
    return text + "。可用工具: " + ", ".join(names)


def _dispatch(name: str, a: dict, cfg) -> str:
    handler = _HANDLERS.get(name)
    if handler is not None:
        return handler(a, cfg)
    result = run_skill(name, a, cfg)
    if result is not None:
        return result
    return _unknown_tool(name, cfg)


def execute(name: str, a: dict, cfg) -> str:
    args = _normalize_args(name, a) if isinstance(a, dict) else {}
    guard = getattr(cfg, "_tool_guard", None)
    if not isinstance(guard, dict):
        guard = {}
        cfg._tool_guard = guard
    key = _call_key(name, args)
    entry = guard.get(key) or {}
    failed_count = int(entry.get("failed", 0))
    # 本次若是第 DUPLICATE_LIMIT 次失败则直接拦(前 DUPLICATE_LIMIT-1 次放行让模型看到错误)
    if failed_count >= DUPLICATE_LIMIT - 1:
        # 真实失败次数不再累加（被拦下的调用并没有真的执行），单独记拦截次数，
        # 否则文案会变成"已失败 15 次"，误导弱模型以为再试一次就能成功。
        blocked_count = int(entry.get("blocked", 0)) + 1
        guard[key] = {"failed": failed_count, "blocked": blocked_count}
        if len(guard) > 64:  # 防膨胀: 超限时只保留计数最大的几条
            for k in sorted(guard, key=lambda k: guard[k].get("failed", 0)
                            + guard[k].get("blocked", 0))[:-32]:
                guard.pop(k, None)
        return (f"{BLOCKED_PREFIX}: 相同参数的调用已实际失败 {failed_count} 次，"
                f"这是第 {blocked_count} 次拦截，已跳过执行。"
                "同样的调用再执行也不会成功，不要重试；请立刻换一种方法，"
                "或直接告诉用户为什么失败。")
    if name != "shell_session":
        # 轮询会话本来就会重复同一调用，不按普通工具的循环规则拦截。
        loop_error = _loop_error(cfg, key, name)
        if loop_error:
            return loop_error
    try:
        result = _dispatch(name, args, cfg)
    except Exception:
        guard[key] = {"failed": failed_count + 1}
        raise
    # 错误结果(未抛异常但 is_error)也计失败; 成功清零, 非连续失败不累计
    guard[key] = {"failed": failed_count + 1 if is_error_result(result) else 0}
    if name != "shell_session" and not is_error_result(result):
        # 只把成功调用计入循环窗口；失败调用由重复失败保护处理，也避免
        # read_file→edit_file 因文件过期失败、重读后成功这种正常流程被误判。
        _remember_call(cfg, key, name)
    return result


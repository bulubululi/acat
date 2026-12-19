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

GREP_MAX_MATCHES = 50
GREP_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".mypy_cache", ".pytest_cache",
}
DUPLICATE_LIMIT = 3
LOOP_WINDOW = 12
MAX_BATCH_EDITS = 50
GLOB_MAX_MATCHES = 200
GREP_TIME_LIMIT = 12
GLOB_TIME_LIMIT = 12
DEFAULT_SHELL_YIELD_MS = 10000
MAX_SHELL_SESSIONS = 16
LIVE_PREVIEW_MAX = 15
LIVE_LINE_MAX = 120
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


def safe_path(root: str, rel, extra_roots=()) -> str:
    """把路径解析到 root 或 extra_roots 内；越界（含符号链接指向外部）时抛出 ValueError。"""
    rel = "" if rel is None else str(rel)
    p = os.path.realpath(os.path.join(root, rel or "."))
    roots = [os.path.realpath(root)]
    for extra in extra_roots:
        if extra:
            roots.append(os.path.realpath(extra))
    for base in roots:
        if p == base or p.startswith(base.rstrip(os.sep) + os.sep):
            return p
    raise ValueError(_oob_error(root, rel))


def _oob_error(root: str, rel: str) -> str:
    """越界报错带上根目录和项目内同名文件提示，帮模型一步改用相对路径。"""
    msg = (f"路径越界: {rel}（项目根目录是 {root}，"
           f"只能访问根目录和临时目录内的文件，请用相对根目录的路径）")
    base = os.path.basename(str(rel or "").rstrip(os.sep))
    if not base:
        return msg
    hits = []
    try:
        count = 0
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
            for name in files:
                if name == base:
                    hit = os.path.relpath(os.path.join(dirpath, name), root)
                    if hit not in hits:
                        hits.append(hit)
            count += 1 + len(dirs) + len(files)
            if count > 20000:
                break  # 项目太大就放弃查找，只给根目录提示
    except OSError:
        pass
    if hits:
        shown = "、".join(hits[:3])
        more = f"（等{len(hits)}处）" if len(hits) > 3 else ""
        msg += f"；项目内有 {shown}{more}，直接用相对路径即可"
    return msg


def _path(cfg, rel):
    """解析路径: 相对路径基于 root, 绝对路径直接使用（不再限制在根目录内）。"""
    rel = "" if rel is None else str(rel)
    p = os.path.realpath(os.path.join(cfg.root, rel or "."))
    return p


def _as_int(value, default: int, minimum: int) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    return max(value, minimum)


def _as_bool(value, default: bool = False) -> bool:
    """容忍小模型把布尔参数写成字符串: 'false' 不能被当成真。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "y", "on"):
            return True
        if text in ("false", "0", "no", "n", "off", ""):
            return False
    return default


DEFAULT_CAP_KEEP = 1600


def _cap(text: str, limit: int, cfg=None, tool: str = "") -> str:
    """超长输出截断: 完整原文落盘并建全文索引, 上下文只留首尾。

    首尾合计默认最多 ``cfg.cap_keep`` 字符（默认 1600），其余细节让模型用
    ``search_tool_log`` 从索引里按关键词取回；索引失败时退回旧的 limit 首尾。
    """
    text = text or ""
    if len(text) <= limit:
        return text
    log_path = ""
    indexed = False
    if cfg is not None:
        try:
            log_dir = os.path.join(cfg.temp_root, "acat_tool_logs")
            os.makedirs(log_dir, exist_ok=True)
            stamp = time.strftime("%H%M%S")
            fd, tmp = tempfile.mkstemp(prefix=f"{tool or 'tool'}_{stamp}_",
                                       suffix=".log", dir=log_dir)
            with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
                f.write(text)
            log_path = tmp
        except OSError:
            log_path = ""
        if log_path:
            try:
                indexed = tool_index.index_output(cfg, log_path, tool, text)
            except Exception:
                indexed = False
    keep = limit
    if indexed:
        try:
            configured = int(getattr(cfg, "cap_keep", DEFAULT_CAP_KEEP))
        except (TypeError, ValueError):
            configured = DEFAULT_CAP_KEEP
        keep = max(1, min(limit, configured))
    head = text[:keep // 2]
    tail = text[-(keep - keep // 2):] if keep else ""
    omitted = len(text) - len(head) - len(tail)
    if indexed:
        source = f"; 完整原文已索引: {log_path}（用 search_tool_log 检索）"
    else:
        source = f"; 完整原文: {log_path}" if log_path else ""
    note = (f"\n...[已省略中间 {omitted} 字符, 共 {len(text)} 字符"
            + source + "]...\n")
    # minified 特征: 行数极少而平均行长极大 -> 提醒模型别整读
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) <= 20 and len(text) > 8000:
        note += "[警告: 这是压缩/minified 文件。不要整读, 用 grep 定位需要的标识符]\n"
    capped = head + note + tail
    if len(capped) > limit + 200:  # 极端兜底
        capped = capped[:limit] + f"\n...[已达上限, 完整原文: {log_path}]"
    return capped


def is_error_result(text: str) -> bool:
    """按现有工具的返回约定判断一次工具执行是否失败。"""
    text = text or ""
    if text.startswith(ERROR_PREFIXES):
        return True
    if text.startswith("exit="):
        code = text[5:].split(None, 1)[0] if len(text) > 5 else ""
        return code not in ("0", "")
    return False


def _remember_read(cfg, rel) -> None:
    """记住最近一次 read_file 的路径，用于 edit_file 缺 path 时给出提示。"""
    if isinstance(rel, str) and rel.strip():
        cfg._last_read_path = rel.strip()


def _file_signature(path: str):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def _file_states(cfg):
    states = getattr(cfg, "_file_states", None)
    if not isinstance(states, dict):
        states = {}
        cfg._file_states = states
    return states


def _remember_file_state(cfg, path: str) -> None:
    signature = _file_signature(path)
    if signature is not None:
        _file_states(cfg)[path] = signature


def _clear_edit_history(cfg, path: str) -> None:
    history = getattr(cfg, "_edit_history", None)
    if isinstance(history, list):
        history[:] = [key for key in history if key[0] != path]


def _record_read_state(cfg, path: str, rel: str) -> None:
    previous = _file_states(cfg).get(path)
    current = _file_signature(path)
    if previous is not None and current != previous:
        _clear_edit_history(cfg, path)
    _remember_read(cfg, rel)
    _remember_file_state(cfg, path)


def _file_state_error(cfg, path: str, rel: str, action: str):
    states = _file_states(cfg)
    if path not in states:
        return (f"错误: {action}前需要先 read_file 查看当前内容: {rel}"
                "（本次会话尚未读取该文件）")
    if _file_signature(path) != states[path]:
        return (f"错误: {rel} 在读取后已被修改（可能由 run_shell 或外部编辑器改动）；"
                "请先重新 read_file 再修改，不要基于旧内容继续编辑。")
    return None


def _missing_path_error(tool: str, example: str, cfg) -> str:
    msg = f"错误: 缺少 path（{tool} 必填）。示例: {example}"
    last = getattr(cfg, "_last_read_path", None)
    if last:
        msg += f"；最近读取的文件: {last}"
    return msg


def _dir_entries(directory: str, limit: int = 20):
    """列出目录前 limit 个条目，目录名加 /。"""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [name + ("/" if os.path.isdir(os.path.join(directory, name)) else "")
            for name in names[:limit]]


def _path_error(action: str, rel, p: str, cfg) -> str:
    """路径不存在或类型不符时，附上根目录与最近存在目录的条目，减少模型猜路径。"""
    msg = f"错误: {action}: {rel}"
    if os.path.exists(p):
        if os.path.isdir(p):
            extra = f"{rel} 是目录"
            entries = _dir_entries(p)
            if entries:
                extra += f"，里面有: {' '.join(entries)}"
        else:
            extra = f"{rel} 是文件"
        return f"{msg}（{extra}；根目录: {cfg.root}）"
    parent = os.path.dirname(p)
    while parent and not os.path.isdir(parent):
        upper = os.path.dirname(parent)
        if upper == parent:
            break
        parent = upper
    root = os.path.realpath(cfg.root)
    parts = [f"根目录: {cfg.root}"]
    if parent and os.path.isdir(parent):
        rel_parent = os.path.relpath(os.path.realpath(parent), root)
        where = "根目录" if rel_parent == "." else f"最近的目录 {rel_parent}/"
        entries = _dir_entries(parent)
        parts.append(f"{where}里有: {' '.join(entries) or '(空)'}")
    return f"{msg}（{'；'.join(parts)}）"


def _match_line_numbers(content: str, needle: str, limit: int = 10):
    """返回 needle 每次非重叠出现的起始行号。"""
    lines = []
    start = 0
    step = len(needle) or 1
    while len(lines) < limit:
        idx = content.find(needle, start)
        if idx < 0:
            break
        lines.append(content.count("\n", 0, idx) + 1)
        start = idx + step
    return lines


def _clip_line(line: str, limit: int = 200) -> str:
    return line if len(line) <= limit else line[:limit] + "…"


def _mismatch_hint(content: str, old: str) -> str:
    """old_string 未找到时，给出文件现状和一段最接近的上下文。"""
    lines = content.splitlines()
    if not lines:
        return "文件当前为空。"
    probes = [line.strip() for line in old.splitlines() if line.strip()][:3]
    for probe in probes:
        for number, line in enumerate(lines, 1):
            if line.strip() == probe:
                start = max(1, number - 2)
                end = min(len(lines), number + 2)
                snippet = "\n".join(
                    f"  {n}: {_clip_line(lines[n - 1])}"
                    for n in range(start, end + 1))
                return (f"文件现在共 {len(lines)} 行；最接近现有内容在行 {number} 附近:\n"
                        f"{snippet}")
    return f"文件现在共 {len(lines)} 行；old_string 在文件中已不存在。"


def _edit_key(path: str, old: str, new: str, replace_all: bool):
    return (path, old, new, bool(replace_all))


def _edit_history(cfg):
    history = getattr(cfg, "_edit_history", None)
    if not isinstance(history, list):
        history = []
        cfg._edit_history = history
    return history


def _remember_edit(cfg, key) -> None:
    history = _edit_history(cfg)
    if key in history:
        history.remove(key)
    history.append(key)
    if len(history) > 64:
        del history[:-64]


def _fsync_directory(directory: str) -> None:
    try:
        directory_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    except OSError:
        pass
    finally:
        os.close(directory_fd)


def _atomic_write(path: str, text: str) -> None:
    """先写同目录临时文件再替换，避免中途失败留下截断文件。"""
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".agent-write-", dir=directory)
    try:
        file_obj = os.fdopen(fd, "w", encoding="utf-8", newline="")
        fd = -1
        with file_obj:
            file_obj.write(text)
            file_obj.flush()
            os.fsync(file_obj.fileno())
        try:
            # 替换会换掉 inode，必须显式保留原文件的可执行位等权限。
            mode = os.stat(path).st_mode & 0o777
        except OSError:
            current_umask = os.umask(0)
            os.umask(current_umask)
            mode = 0o666 & ~current_umask
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        _fsync_directory(directory)
    except BaseException:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _display_path(path: str, cfg) -> str:
    try:
        return os.path.relpath(path, cfg.root)
    except ValueError:
        return path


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


def _list_dir(a: dict, cfg) -> str:
    rel = a.get("path", ".")
    p = _path(cfg, rel)
    if not os.path.isdir(p):
        return _path_error("不是目录", rel, p, cfg)
    entries = sorted(os.listdir(p))
    shown = entries[:200]
    lines = []
    for name in shown:
        is_dir = os.path.isdir(os.path.join(p, name))
        lines.append(name + ("/" if is_dir else ""))
    out = "\n".join(lines) if lines else "(空目录)"
    if len(entries) > len(shown):
        out += f"\n... 共 {len(entries)} 项, 仅显示前 {len(shown)} 项"
    return out


def _read_file(a: dict, cfg) -> str:
    rel = a.get("path")
    if not rel:
        return _missing_path_error(
            "read_file", '{"path": "相对路径.txt"}', cfg)
    p = _path(cfg, rel)
    if not os.path.isfile(p):
        return _path_error("不是文件", rel, p, cfg)
    offset = _as_int(a.get("offset"), 1, 1)
    limit = min(_as_int(a.get("limit"), cfg.read_lines, 1), 200)

    chunk = []
    used = 0
    consumed = 0
    total = 0
    mid_line_truncated = False
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for total, line in enumerate(f, 1):
                if total == 1 and "\x00" in line:
                    return f"错误: {rel} 看起来是二进制文件, 未读取"
                if total < offset:
                    continue
                if consumed >= limit or used >= cfg.max_chars:
                    continue
                remain = cfg.max_chars - used
                if len(line) > remain:
                    chunk.append(line[:remain])
                    used = cfg.max_chars
                    consumed += 1
                    mid_line_truncated = True
                else:
                    chunk.append(line)
                    used += len(line)
                    consumed += 1
    except OSError as e:
        return f"读取失败: {e}"

    if total == 0:
        _record_read_state(cfg, p, rel)
        return "(空文件)"
    if offset > total:
        return f"错误: offset={offset} 超出文件行数({total})"

    out = "".join(chunk)
    notes = []
    if mid_line_truncated:
        notes.append(f"第 {offset + consumed - 1} 行超过字符上限, 已截断")
    elif offset + consumed <= total:
        notes.append(f"共 {total} 行, 可用 offset={offset + consumed} 继续读取")
    if notes:
        out += "\n...[read_file: " + "; ".join(notes) + "]"
    _record_read_state(cfg, p, rel)
    return out


def _write_file(a: dict, cfg) -> str:
    rel = a.get("path")
    if not rel:
        return _missing_path_error(
            "write_file", '{"path": "相对路径.txt", "content": "内容"}', cfg)
    content = a.get("content", "")
    if not isinstance(content, str):
        content = str(content)
    p = _path(cfg, rel)
    if p == cfg.root:
        return "错误: 不能写入根目录"
    if os.path.isdir(p):
        return f"错误: 目标是目录: {rel}"
    existed = os.path.exists(p)
    if existed:
        error = _file_state_error(cfg, p, rel, "覆盖")
        if error:
            return error
    try:
        parent = os.path.dirname(p)
        if parent:
            os.makedirs(parent, exist_ok=True)
        _atomic_write(p, content)
    except (OSError, UnicodeError) as e:
        return f"写入失败: {e}"
    _clear_edit_history(cfg, p)
    _remember_file_state(cfg, p)
    return f"已写入 {rel} ({len(content)} 字符)"


def _edit_items(a: dict):
    edits = a.get("edits")
    default_replace_all = _as_bool(a.get("replace_all"))
    if edits is not None:
        if not isinstance(edits, list) or not edits:
            return None, "错误: edits 必须是非空数组"
        if (a.get("old_string") not in (None, "")
                or a.get("new_string") not in (None, "")):
            return None, "错误: edits 与 old_string/new_string 只能二选一"
        if len(edits) > MAX_BATCH_EDITS:
            return None, f"错误: edits 一次最多 {MAX_BATCH_EDITS} 项"
        items = []
        for index, raw in enumerate(edits, 1):
            if not isinstance(raw, dict):
                return None, f"错误: edits 第 {index} 项必须是对象"
            old = raw.get("old_string", raw.get("old"))
            new = raw.get("new_string", raw.get("new"))
            if not isinstance(old, str) or old == "":
                return None, f"错误: edits 第 {index} 项 old_string 必须是非空字符串"
            if not isinstance(new, str):
                return None, f"错误: edits 第 {index} 项 new_string 必须是字符串"
            replace_all = _as_bool(raw.get(
                "replace_all", raw.get("replaceAll", default_replace_all)))
            items.append((old, new, replace_all))
        return items, None
    old = a.get("old_string")
    new = a.get("new_string")
    if not isinstance(old, str) or old == "":
        return None, "错误: old_string 必须是非空字符串"
    if not isinstance(new, str):
        return None, "错误: new_string 必须是字符串"
    return [(old, new, default_replace_all)], None


def _edit_file(a: dict, cfg) -> str:
    rel = a.get("path")
    if not rel:
        return _missing_path_error(
            "edit_file",
            '{"path": "相对路径.txt", "old_string": "原内容", "new_string": "新内容"}',
            cfg)
    items, error = _edit_items(a)
    if error:
        return error
    p = _path(cfg, rel)
    if not os.path.isfile(p):
        return _path_error("不是文件", rel, p, cfg)
    try:
        with open(p, encoding="utf-8", newline="") as f:
            content = f.read()
    except UnicodeDecodeError:
        return f"错误: {rel} 不是 UTF-8 文本, 未修改"
    except OSError as e:
        return f"读取失败: {e}"
    if "\x00" in content:
        return f"错误: {rel} 看起来是二进制文件, 未修改"
    error = _file_state_error(cfg, p, rel, "修改")
    if error:
        return error

    updated = content
    applied_total = 0
    applied_edits = 0
    skipped = 0
    keys = []
    for index, (old, new, replace_all) in enumerate(items, 1):
        count = updated.count(old)
        key = _edit_key(p, old, new, replace_all)
        if count == 0:
            if key in _edit_history(cfg):
                skipped += 1
                continue
            if new and new in updated:
                message = (f"未修改: old_string 未找到，但 new_string 已存在于 {rel}；"
                           "可能是上次编辑已生效，请 read_file 确认后再决定，"
                           "不要重复同一编辑")
            else:
                message = ("错误: 未找到要替换的内容; old_string 必须与文件内容完全一致。"
                           + _mismatch_hint(updated, old))
            if len(items) > 1:
                detail = message[3:] if message.startswith("错误: ") else message
                return f"错误: 第 {index} 个 edit 失败: {detail}"
            return message
        if count > 1 and not replace_all:
            lines = _match_line_numbers(updated, old)
            where = "、".join(str(n) for n in lines)
            if count > len(lines):
                where += " 等"
            message = (f"错误: old_string 匹配到 {count} 处（行 {where}）, "
                       "请提供更长的上下文或设置 replace_all=true")
            if len(items) > 1:
                detail = message[3:] if message.startswith("错误: ") else message
                return f"错误: 第 {index} 个 edit 失败: {detail}"
            return message
        if replace_all:
            updated = updated.replace(old, new)
            applied_total += count
        else:
            updated = updated.replace(old, new, 1)
            applied_total += 1
        applied_edits += 1
        keys.append(key)

    if applied_edits == 0:
        if len(items) == 1:
            return (f"已应用过: old_string 未找到，但同一编辑本会话已成功执行过，"
                    f"本次未修改: {rel}（无需重复同一编辑）")
        return f"已应用过: 全部 {len(items)} 个编辑本会话已成功执行过，本次未修改: {rel}"

    try:
        _atomic_write(p, updated)
    except (OSError, UnicodeError) as e:
        return f"写入失败: {e}"
    for key in keys:
        _remember_edit(cfg, key)
    _remember_file_state(cfg, p)
    if len(items) == 1:
        return f"已替换 {applied_total} 处: {rel}"
    message = f"已应用 {applied_edits} 个编辑（共替换 {applied_total} 处）: {rel}"
    if skipped:
        message += f"，跳过 {skipped} 个已应用编辑"
    return message


def _signal_process_group(proc, sig) -> None:
    if os.name == "nt":
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()
        return
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        try:
            if sig == signal.SIGKILL:
                proc.kill()
            else:
                proc.terminate()
        except OSError:
            pass


def _cwd_hint(cmd: str, returncode: int, out: str, cfg) -> str:
    """cd 到不存在目录时, 在错误里附上真实工作目录, 让模型不必瞎猜路径。"""
    if returncode == 0 or not str(cmd).lstrip().startswith("cd"):
        return out
    if "No such file or directory" not in out:
        return out
    return out.rstrip("\n") + f"\n(当前工作目录: {cfg.root})"


_DANGEROUS_RE = re.compile(
    r"\bmkfs(\.\w+)?\b|\bdd\s+if=|\bshred\b|:\(\)\s*\{|"
    r"wget\b[^|]*\|\s*(ba)?sh|curl\b[^|]*\|\s*(ba)?sh|"
    r"\bchmod\s+-R\s+777\s+/")

_INTERACTIVE_RE = re.compile(
    r"\bgh\s+auth\s+(?:login|refresh)\b|"
    r"\b(?:npm|yarn|pnpm|docker|heroku|firebase|vercel|netlify)\s+login\b|"
    r"\baws\s+configure\b|\baz\s+login\b|\bgcloud\s+auth\s+login\b|"
    r"(?:^|[;&]\s*)(?:vim|vi|nano|emacs|less|more|top|htop|watch|man)\b|"
    r"(?:^|[;&]\s*)read\b|"
    r"\bpasswd\b")


def _reject_interactive(cmd: str):
    """后台模式不能运行交互式命令；前台允许，但可能阻塞当前轮。"""
    if _INTERACTIVE_RE.search(cmd):
        return (f"错误: 交互式命令不能后台执行: {cmd[:120]}。"
                "请前台运行，或让用户在系统终端手动执行。")
    return None


def _reject_dangerous(cmd: str):
    """高危命令直接拒绝, 不执行; 返回 None 表示放行。"""
    if _DANGEROUS_RE.search(cmd):
        return (f"错误: 拒绝执行高危命令: {cmd[:120]}。"
                f"如确需执行, 请让用户手动操作。")
    # 递归强删只拦危险目标(绝对路径/家目录/上级目录), 项目内相对路径放行
    target = _rm_dangerous_target(cmd)
    if target:
        return (f"错误: 拒绝递归删除 {target}。"
                f"项目内相对路径可以删, 根/家目录等请让用户手动操作。")
    return None


def _rm_dangerous_target(cmd: str):
    """在复合命令里找递归强删危险目标的 rm 调用, 返回该目标; 没有返回 None。"""
    for segment in re.split(r"&&|\|\||[;|\n]", cmd):
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            continue
        i = 0
        # 跳过前置 env 赋值与 sudo/env/command 等前缀
        while i < len(tokens) and (
                re.match(r"^[A-Za-z_]\w*=", tokens[i])
                or tokens[i] in ("sudo", "env", "command", "nohup")):
            i += 1
        if i >= len(tokens) or os.path.basename(tokens[i]) != "rm":
            continue
        recursive = force = False
        targets = []
        end_opts = False
        for tok in tokens[i + 1:]:
            if not end_opts and tok == "--":
                end_opts = True
            elif not end_opts and tok.startswith("--"):
                name = tok.split("=", 1)[0]
                if name == "--recursive":
                    recursive = True
                elif name == "--force":
                    force = True
            elif not end_opts and tok.startswith("-") and len(tok) > 1:
                if "r" in tok[1:] or "R" in tok[1:]:
                    recursive = True
                if "f" in tok[1:]:
                    force = True
            else:
                targets.append(tok)
        if not (recursive and force):
            continue
        for target in targets:
            if target.startswith(("/", "~")) or ".." in target.split("/"):
                return target
    return None


def _tty_available() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty()
                    and sys.stdout and sys.stdout.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _shell_sessions(cfg):
    sessions = getattr(cfg, "_shell_sessions", None)
    if not isinstance(sessions, dict):
        sessions = {}
        cfg._shell_sessions = sessions
    return sessions


def running_shell_count(cfg) -> int:
    """正在运行的后台 shell 会话数（供状态栏显示）。"""
    sessions = getattr(cfg, "_shell_sessions", None)
    if not isinstance(sessions, dict):
        return 0
    count = 0
    for session in sessions.values():
        proc = session.get("proc") if isinstance(session, dict) else None
        if proc is not None and proc.poll() is None:
            count += 1
    return count


def _read_log_delta(path: str, offset):
    """从上次读取位置读新增输出；offset 使用文本模式 tell 的不透明游标。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            if offset:
                f.seek(offset)
            text = f.read()
            return text, f.tell()
    except (OSError, ValueError):
        return "", offset


def _read_log_all(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _tail_text(path: str, max_chars: int = 800) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_chars * 4))
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")[-max_chars:]


def _new_shell_log(cfg) -> str:
    log_dir = os.path.join(cfg.temp_root, "acat_bg_logs")
    os.makedirs(log_dir, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="shell_", suffix=".log", dir=log_dir)
    os.close(fd)
    return path


def _spawn_shell(cmd: str, cfg, log_path: str):
    with open(log_path, "wb") as log_file:
        return subprocess.Popen(
            cmd, shell=True, cwd=cfg.root,
            stdin=subprocess.DEVNULL, stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"),
        )


def _terminate_shell_process(proc) -> None:
    if proc.poll() is not None:
        return
    _signal_process_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        _signal_process_group(proc, signal.SIGKILL)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _resolve_yield_ms(a: dict, cfg) -> int:
    raw = a.get("yield_ms")
    if raw is None:
        raw = getattr(cfg, "shell_yield_ms", DEFAULT_SHELL_YIELD_MS)
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        value = int(getattr(cfg, "shell_yield_ms", DEFAULT_SHELL_YIELD_MS))
    return max(0, min(value, 600000))


def _cleanup_shell_sessions(cfg=None) -> None:
    """退出时终止所有未结束的后台会话，避免孤儿进程。"""
    sessions = _shell_sessions(cfg) if cfg is not None else {}
    for session in list(sessions.values()):
        proc = session.get("proc")
        if proc is not None and proc.poll() is None:
            _signal_process_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + 3
    for session in list(sessions.values()):
        proc = session.get("proc")
        if proc is None or proc.poll() is not None:
            continue
        try:
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            _signal_process_group(proc, signal.SIGKILL)


def _register_shell_session(cfg, proc, cmd: str, log_path: str):
    sessions = _shell_sessions(cfg)
    if not getattr(cfg, "_cleanup_registered", False):
        cfg._cleanup_registered = True
        atexit.register(_cleanup_shell_sessions, cfg)
    if len(sessions) >= MAX_SHELL_SESSIONS:
        for sid in list(sessions):
            if sessions[sid]["proc"].poll() is not None:
                sessions.pop(sid, None)
    if len(sessions) >= MAX_SHELL_SESSIONS:
        return None
    seq = int(getattr(cfg, "_shell_session_seq", 0)) + 1
    cfg._shell_session_seq = seq
    sid = f"sh{seq}"
    sessions[sid] = {
        "id": sid, "proc": proc, "cmd": cmd, "log": log_path,
        "started": time.time(), "offset": 0,
    }
    # 后台线程负责回收；poll 也可以直接检查 proc.poll()。
    threading.Thread(target=proc.wait, daemon=True).start()
    return sid


def _shell_background_result(proc, sid: str, log_path: str,
                             background: bool, yield_s: float) -> str:
    if background:
        head = f"已后台启动 PID={proc.pid}，session_id={sid}；日志: {log_path}"
    else:
        head = (f"命令运行超过 {yield_s:g} 秒，已转入后台；"
                f"PID={proc.pid}，session_id={sid}；日志: {log_path}")
    tail = _tail_text(log_path, 800)
    lines = [
        head,
        f'用 shell_session(action="poll", session_id="{sid}") 查看新输出，'
        f'action="kill" 停止。',
    ]
    if tail:
        lines.append("当前输出尾部:")
        lines.append(tail.rstrip())
    else:
        lines.append("当前输出: (暂无)")
    return "\n".join(lines)


def _shell_session_message(action: str, session: dict, cfg,
                           wait_seconds: float = 0.0) -> str:
    proc = session["proc"]
    sid = session["id"]
    if action == "poll":
        deadline = time.time() + max(0.0, min(wait_seconds, 120.0))
        text, offset = _read_log_delta(session["log"], session.get("offset", 0))
        while not text and proc.poll() is None and time.time() < deadline:
            time.sleep(0.5)
            text, offset = _read_log_delta(session["log"], session.get("offset", 0))
        session["offset"] = offset
        rc = proc.poll()
        status = "running" if rc is None else f"finished(exit={rc})"
        elapsed = max(0.0, time.time() - session["started"])
        label = "已运行" if rc is None else "耗时"
        if text:
            session["idle_polls"] = 0
            body = _cap(text, cfg.max_output, cfg, "run_shell")
        else:
            session["idle_polls"] = session.get("idle_polls", 0) + 1
            if session["idle_polls"] >= 5:
                return (f"错误: 会话 {sid} 已连续 {session['idle_polls']} 次 poll 无新输出，"
                        "拒绝继续轮询。请改用 run_shell 查看日志文件，"
                        "或做其他事，等有新进展再 poll。")
            body = "(没有新输出)"
            if session["idle_polls"] >= 3:
                body += (f"\n注意: 已连续 {session['idle_polls']} 次无新输出，"
                         "不要继续 poll 刷步数；可改用 run_shell 查日志文件。")
        return f"会话: {sid}\n状态: {status} · {label} {elapsed:.0f}s\n{body}"
    if action == "kill":
        if proc.poll() is not None:
            return f"会话已结束: {sid}（exit={proc.returncode}）"
        _terminate_shell_process(proc)
        return f"已终止会话: {sid}（exit={proc.returncode}）"
    return "错误: action 必须是 list、poll 或 kill"


def _shell_session(a: dict, cfg) -> str:
    action = str(a.get("action") or "").strip().lower()
    sessions = _shell_sessions(cfg)
    if action == "list":
        if not sessions:
            return "没有 shell 会话"
        lines = ["shell 会话:"]
        for sid, session in sorted(
                sessions.items(), key=lambda item: item[1]["started"]):
            proc = session["proc"]
            status = ("running" if proc.poll() is None
                      else f"finished(exit={proc.returncode})")
            elapsed = max(0.0, time.time() - session["started"])
            cmd = " ".join(str(session["cmd"]).split())[:100]
            lines.append(f"- {sid} · {status} · {elapsed:.0f}s · {cmd}\n"
                         f"  日志: {session['log']}")
        return "\n".join(lines)
    if action not in ("poll", "kill"):
        return "错误: action 必须是 list、poll 或 kill"
    sid = a.get("session_id")
    if not isinstance(sid, str) or not sid.strip():
        return "错误: 缺少 session_id"
    sid = sid.strip()
    session = sessions.get(sid)
    if session is None:
        return f"错误: 没有这个 shell 会话: {sid}"
    try:
        wait = float(a.get("wait_seconds", 30))
    except (TypeError, ValueError):
        wait = 30.0
    return _shell_session_message(action, session, cfg, wait)


def _run_shell_terminal(cmd: str, cfg) -> str:
    """把当前终端直接交给交互式命令；用户结束后自动返回 acat。"""
    if not _tty_available():
        return ("错误: 交互式命令需要 TTY（当前 acat 的 stdin/stdout 不是终端）；"
                "请在普通终端里运行，或让用户手动执行。")
    ui = getattr(cfg, "ui", None)
    tty_fd = None
    saved_term = None
    if termios is not None:
        try:
            tty_fd = sys.stdin.fileno()
            saved_term = termios.tcgetattr(tty_fd)
        except (AttributeError, OSError, ValueError):
            saved_term = None
    old_handlers = {}
    if os.name != "nt":
        for sig in (signal.SIGINT, signal.SIGQUIT):
            try:
                old_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda *_args: None)
            except (OSError, ValueError):
                pass
    def note(text):
        if ui is not None:
            print(ui.paint(text, ui.DIM), flush=True)
        else:
            print(text, flush=True)
    code = None
    try:
        note("— 交互式命令已接管终端；结束后自动返回 acat —")
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            proc = subprocess.Popen(str(cmd), shell=True, cwd=cfg.root)
        except OSError as e:
            return f"启动命令失败: {e}"
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            try:
                proc.terminate()
            except OSError:
                pass
            raise
    finally:
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass
        if saved_term is not None and tty_fd is not None:
            try:
                termios.tcsetattr(tty_fd, termios.TCSADRAIN, saved_term)
            except (OSError, ValueError):
                pass
    note(f"— 交互式命令结束（exit={code}）—")
    return (f"exit={code}\n"
            "（交互式命令已在当前终端执行，输出没有返回给模型）")


def _wait_live(proc, log_path: str, wait_s: float, ui) -> int:
    started = time.monotonic()
    offset = 0
    shown = 0
    live_truncated = 0

    def show_new():
        nonlocal offset, shown, live_truncated
        text, offset = _read_log_delta(log_path, offset)
        if not text:
            return
        for line in text.splitlines():
            if shown >= LIVE_PREVIEW_MAX:
                break
            if len(line) > LIVE_LINE_MAX:
                live_truncated += len(line) - LIVE_LINE_MAX
                line = line[:LIVE_LINE_MAX] + f"…(本行共{len(line)}字符)"
            ui.transient_write(line + "\n")
            shown += 1

    while True:
        show_new()
        if proc.poll() is not None:
            show_new()
            break
        if time.monotonic() - started >= wait_s:
            break
        time.sleep(0.05)
    return live_truncated


def _run_shell_session(cmd: str, cfg, a: dict, ui, background: bool) -> str:
    yield_ms = 0 if background else _resolve_yield_ms(a, cfg)
    yield_s = yield_ms / 1000.0
    hard_s = cfg.shell_timeout
    try:
        log_path = _new_shell_log(cfg)
        proc = _spawn_shell(cmd, cfg, log_path)
    except OSError as e:
        return f"启动命令失败: {e}"

    if background:
        sid = _register_shell_session(cfg, proc, cmd, log_path)
        if sid is None:
            _terminate_shell_process(proc)
            return (f"错误: 后台会话过多（最多 {MAX_SHELL_SESSIONS} 个），"
                    "请先用 shell_session kill 停止旧会话。")
        return _shell_background_result(proc, sid, log_path, True, 0.0)

    wait_s = min(yield_s, hard_s)
    transient = False
    if ui is not None:
        try:
            transient = bool(ui.transient_begin("命令输出"))
        except Exception:
            transient = False
    live_truncated = 0
    if transient:
        try:
            live_truncated = _wait_live(proc, log_path, wait_s, ui)
        except KeyboardInterrupt:
            _terminate_shell_process(proc)
            raise
        finally:
            try:
                ui.transient_end()
            except Exception:
                pass
    else:
        try:
            proc.wait(timeout=max(0, wait_s))
        except subprocess.TimeoutExpired:
            pass
        except KeyboardInterrupt:
            _terminate_shell_process(proc)
            raise

    if proc.poll() is not None:
        out = _read_log_all(log_path)
        note = (f"\n(实时显示截断 {live_truncated} 字符, 完整输出已给模型)"
                if live_truncated else "")
        text = _cwd_hint(cmd, proc.returncode,
                         f"exit={proc.returncode}\n{out}{note}", cfg)
        return _cap(text, cfg.max_output, cfg, "run_shell")

    if hard_s <= yield_s:
        _terminate_shell_process(proc)
        out = _read_log_all(log_path)
        return _cap(f"命令超时({hard_s}s), 已终止\n{out}",
                    max(cfg.max_output, 200), cfg, "run_shell")

    sid = _register_shell_session(cfg, proc, cmd, log_path)
    if sid is None:
        _terminate_shell_process(proc)
        return (f"错误: 后台会话过多（最多 {MAX_SHELL_SESSIONS} 个），"
                "请先用 shell_session kill 停止旧会话。")
    return _shell_background_result(proc, sid, log_path, False, yield_s)


def _run_shell_common(a: dict, cfg, ui=None) -> str:
    if not cfg.allow_shell:
        return "错误: 未启用 shell 执行（启动时用了 --no-shell）"
    cmd = a.get("cmd")
    reject = _reject_dangerous(cmd or "")
    if reject:
        return reject
    if not cmd:
        return "错误: 缺少 cmd"
    background = _as_bool(a.get("background"))
    wants_tty = _as_bool(a.get("tty")) or bool(
        _INTERACTIVE_RE.search(str(cmd)))
    if background and wants_tty:
        return ("错误: 交互式命令不能后台执行（background=true 与 tty 冲突）；"
                "请前台运行，或让用户手动执行。")
    if wants_tty:
        return _run_shell_terminal(str(cmd), cfg)
    return _run_shell_session(str(cmd), cfg, a, ui, background)


def _run_shell(a: dict, cfg) -> str:
    return _run_shell_common(a, cfg, None)


def _run_shell_live(a: dict, cfg) -> str:
    """执行 shell 命令并实时显示前若干行；超过 yield_ms 自动转后台。"""
    ui = getattr(cfg, "ui", None)
    if ui is None:
        from .ui import Terminal  # 延迟导入, 避免与 ui.py 循环依赖
        ui = Terminal()
        cfg.ui = ui
    return _run_shell_common(a, cfg, ui)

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
        guard[key] = {"failed": failed_count + 1}
        if len(guard) > 64:  # 防膨胀: 超限时只保留计数最大的几条
            for k in sorted(guard, key=lambda k: guard[k].get("failed", 0))[:-32]:
                guard.pop(k, None)
        return (f"错误: 相同参数的调用已失败 {failed_count} 次, 已跳过执行。"
                "请更换参数或思路, 不要重复同样的调用。")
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


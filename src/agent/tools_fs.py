"""文件类工具实现：路径校验、读取、写入、编辑与目录列举。

从 tools.py 拆出，tools.py 重新导出这里的全部名字以保持既有导入路径。
"""
from __future__ import annotations

import os
import tempfile
import time

from . import snapshots, tool_index

MAX_BATCH_EDITS = 50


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
        msg += (f"；项目内有同名文件 {shown}{more}（仅按文件名匹配，未必是同一个文件），"
                "如确需该文件请用相对路径再确认")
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
    snap_note = snapshots.save(cfg, p, rel, "write_file")
    try:
        parent = os.path.dirname(p)
        if parent:
            os.makedirs(parent, exist_ok=True)
        _atomic_write(p, content)
    except (OSError, UnicodeError) as e:
        return f"写入失败: {e}"
    _clear_edit_history(cfg, p)
    _remember_file_state(cfg, p)
    return f"已写入 {rel} ({len(content)} 字符){snap_note}"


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

    snap_note = snapshots.save(cfg, p, rel, "edit_file")
    try:
        _atomic_write(p, updated)
    except (OSError, UnicodeError) as e:
        return f"写入失败: {e}"
    for key in keys:
        _remember_edit(cfg, key)
    _remember_file_state(cfg, p)
    if len(items) == 1:
        return f"已替换 {applied_total} 处: {rel}{snap_note}"
    message = f"已应用 {applied_edits} 个编辑（共替换 {applied_total} 处）: {rel}{snap_note}"
    if skipped:
        message += f"，跳过 {skipped} 个已应用编辑"
    return message


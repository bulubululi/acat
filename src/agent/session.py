"""会话保存/加载：手动快照与自动会话都落盘为 JSON。"""
from __future__ import annotations

import json
import os
import secrets
import time

DEFAULT_SESSION_DIR = os.path.expanduser(
    os.environ.get("AGENT_SESSION_DIR", "~/.Agent/sessions"))


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# 自动会话保留策略：超过天数或数量就从旧的开始删除；手动 /save 文件不动。
AUTO_SESSION_KEEP_DAYS = _env_int("AGENT_AUTO_SESSION_KEEP_DAYS", 30)
AUTO_SESSION_KEEP_COUNT = _env_int("AGENT_AUTO_SESSION_KEEP_COUNT", 100)


def _session_dir() -> str:
    return os.path.realpath(os.path.expanduser(DEFAULT_SESSION_DIR))


def _auto_session_dir() -> str:
    direct = os.environ.get("AGENT_AUTO_SESSION_DIR")
    if direct:
        return os.path.realpath(os.path.expanduser(direct))
    return os.path.join(_session_dir(), "auto")


def _session_path(name: str) -> str:
    return os.path.join(_session_dir(), name)


def _auto_session_path(name: str) -> str:
    return os.path.join(_auto_session_dir(), name)


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _root_base(cfg) -> str:
    base = os.path.basename(cfg.root.rstrip(os.sep)) or "root"
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in base)[:40]


def _new_session_id(cfg) -> str:
    """生成稳定的自动会话 ID（时间 + 根目录 + 随机后缀）。"""
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{_root_base(cfg)}-" + \
        secrets.token_hex(2)


def _write_json_atomic(path: str, data: dict) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.{secrets.token_hex(3)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _save_session(cfg, messages) -> str:
    """把当前会话存为手动快照，返回文件名。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}-{_root_base(cfg)}.json"
    data = {
        "version": 1,
        "saved_at": stamp,
        "root": cfg.root,
        "model": getattr(cfg, "model", ""),
        "messages": messages,
    }
    _write_json_atomic(_session_path(name), data)
    return name


def _save_auto_session(cfg, messages, session_id: str,
                       created_at: str = "") -> str:
    """更新当前自动会话文件，返回文件名。"""
    now = _now_str()
    data = {
        "version": 2,
        "session_id": session_id,
        "created_at": created_at or now,
        "updated_at": now,
        "root": cfg.root,
        "model": getattr(cfg, "model", ""),
        "messages": messages,
    }
    name = f"{session_id}.json"
    _write_json_atomic(_auto_session_path(name), data)
    return name


def _scan_sessions(directory: str):
    result = []
    try:
        names = os.listdir(directory)
    except OSError:
        return result
    for name in sorted(names, reverse=True):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(
                    data.get("messages"), list):
                raise ValueError("结构不符")
            result.append((name, data, None))
        except (OSError, ValueError, json.JSONDecodeError) as e:
            result.append((name, None, str(e)))
    return result


def _list_sessions():
    """列出手动保存的会话，按文件名倒序。"""
    return _scan_sessions(_session_dir())


def _list_auto_sessions():
    """列出自动会话，按最后更新时间倒序。"""
    items = _scan_sessions(_auto_session_dir())
    items.sort(
        key=lambda item: (item[1] or {}).get("updated_at") or item[0],
        reverse=True)
    return items


def _load_session(name: str):
    """按文件名加载手动保存的会话。"""
    with open(_session_path(name), encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ValueError("会话文件结构不符")
    return data["messages"], data


def _load_auto_session(name: str):
    """按文件名加载自动会话。"""
    with open(_auto_session_path(name), encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ValueError("会话文件结构不符")
    return data["messages"], data


def _load_session_any(name: str):
    """按文件名优先从自动目录、再从手动目录加载。

    返回 (messages, data, is_auto)。
    """
    if os.path.exists(_auto_session_path(name)):
        messages, data = _load_auto_session(name)
        return messages, data, True
    messages, data = _load_session(name)
    return messages, data, False


def _prune_auto_sessions(keep_days: int | None = None,
                         keep_count: int | None = None) -> int:
    """删除过期的自动会话，返回删除数量；不碰手动 /save 文件。"""
    days = AUTO_SESSION_KEEP_DAYS if keep_days is None else keep_days
    count = AUTO_SESSION_KEEP_COUNT if keep_count is None else keep_count
    directory = _auto_session_dir()
    try:
        names = [n for n in os.listdir(directory) if n.endswith(".json")]
    except OSError:
        return 0
    entries = []
    for name in names:
        path = os.path.join(directory, name)
        try:
            entries.append((os.path.getmtime(path), path))
        except OSError:
            continue
    entries.sort(reverse=True)
    cutoff = time.time() - days * 86400 if days > 0 else 0
    removed = 0
    for index, (mtime, path) in enumerate(entries):
        if ((count > 0 and index >= count)
                or (cutoff and mtime < cutoff)):
            try:
                os.unlink(path)
                removed += 1
            except OSError:
                pass
    return removed

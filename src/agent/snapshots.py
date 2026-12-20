"""文件修改前自动快照，供 /undo 回滚。

每次 write_file / edit_file 真正落盘前，把目标文件的原始内容（或“原本不存在”
标记）存到 `<temp_root>/acat_snapshots/<项目名-哈希>/`，一个快照一个 json + 可选 bak。
按项目根目录分目录，重启 acat 后仍可撤销。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time

MAX_SNAPSHOTS = 200  # 每个项目保留最近多少个快照


def _project_dir(cfg) -> str:
    root = os.path.realpath(getattr(cfg, "root", ".") or ".")
    name = os.path.basename(root.rstrip(os.sep)) or "root"
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)[:40]
    digest = hashlib.sha1(root.encode("utf-8")).hexdigest()[:8]
    base = getattr(cfg, "temp_root", "") or ""
    base = os.path.realpath(os.path.expanduser(base or "/tmp"))
    return os.path.join(base, "acat_snapshots", f"{safe}-{digest}")


def _next_seq(directory: str) -> int:
    seq = 0
    try:
        for name in os.listdir(directory):
            if name.endswith(".json"):
                try:
                    seq = max(seq, int(name[:-5]))
                except ValueError:
                    pass
    except OSError:
        pass
    return seq + 1


def _prune(directory: str) -> None:
    try:
        names = sorted(n[:-5] for n in os.listdir(directory) if n.endswith(".json"))
    except OSError:
        return
    for stem in names[:-MAX_SNAPSHOTS]:
        for suffix in (".json", ".bak"):
            try:
                os.unlink(os.path.join(directory, stem + suffix))
            except OSError:
                pass


def save(cfg, path: str, rel: str, tool: str) -> str:
    """修改前保存快照；返回备注文本（失败或跳过时说明原因，不抛异常）。"""
    try:
        directory = _project_dir(cfg)
        os.makedirs(directory, exist_ok=True)
        seq = _next_seq(directory)
        stem = f"{seq:06d}"
        existed = os.path.isfile(path)
        meta = {"seq": seq, "path": os.path.realpath(path), "rel": rel,
                "existed": existed, "tool": tool,
                "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        if existed:
            with open(path, "rb") as f:
                raw = f.read()
            with open(os.path.join(directory, stem + ".bak"), "wb") as f:
                f.write(raw)
        with open(os.path.join(directory, stem + ".json"), "w",
                  encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        _prune(directory)
        return ""
    except OSError as e:
        return f"（快照失败，无法 /undo: {e}）"


def list_records(cfg) -> list:
    """按时间从新到旧返回快照记录。"""
    directory = _project_dir(cfg)
    records = []
    try:
        names = sorted((n for n in os.listdir(directory) if n.endswith(".json")),
                       reverse=True)
    except OSError:
        return []
    for name in names:
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        meta["_stem"] = name[:-5]
        records.append(meta)
    return records


def _atomic_restore(path: str, raw: bytes) -> None:
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".agent-undo-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        try:
            mode = os.stat(path).st_mode & 0o777
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def undo(cfg, count: int = 1) -> list:
    """回滚最近 count 次修改；返回每条的说明文字。"""
    records = list_records(cfg)
    if not records:
        return ["没有可撤销的文件修改快照"]
    directory = _project_dir(cfg)
    root = os.path.realpath(getattr(cfg, "root", ".") or ".")
    messages = []
    for meta in records[:count]:
        if len(messages) >= count:
            break
        path = meta.get("path") or ""
        rel = meta.get("rel") or path
        real = os.path.realpath(path)
        if not (real == root or real.startswith(root.rstrip(os.sep) + os.sep)):
            messages.append(f"跳过（路径不在当前项目内）: {rel}")
            continue
        stem = meta.get("_stem")
        try:
            if meta.get("existed"):
                with open(os.path.join(directory, stem + ".bak"), "rb") as f:
                    raw = f.read()
                _atomic_restore(real, raw)
                messages.append(f"已恢复: {rel}（{meta.get('tool', '')} 之前）")
            else:
                if os.path.isfile(real):
                    os.unlink(real)
                    messages.append(f"已删除新建文件: {rel}")
                else:
                    messages.append(f"已不存在，跳过: {rel}")
        except OSError as e:
            messages.append(f"恢复失败: {rel}（{e}）")
            continue
        for suffix in (".json", ".bak"):
            try:
                os.unlink(os.path.join(directory, stem + suffix))
            except OSError:
                pass
    return messages

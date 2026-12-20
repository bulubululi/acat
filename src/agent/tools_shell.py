"""shell 执行类工具：run_shell / shell_session、危险命令拦截、后台会话管理。

从 tools.py 拆出，tools.py 重新导出这里的全部名字以保持既有导入路径。
"""
from __future__ import annotations

import atexit
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time

from .tools_fs import _as_bool, _as_int, _cap

try:
    import termios
except ImportError:  # Windows 等没有 termios 的平台
    termios = None

DEFAULT_SHELL_YIELD_MS = 10000
MAX_SHELL_SESSIONS = 16
LIVE_PREVIEW_MAX = 15
LIVE_LINE_MAX = 120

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
        cmd = " ".join(str(session.get("cmd", "")).split())[:100]
        head = f"会话: {sid} · {cmd}\n状态: {status} · {label} {elapsed:.0f}s\n日志: {session['log']}"
        return f"{head}\n{body}"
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
    # 命令一开始就打印日志地址，不用等运行结束
    if ui is not None:
        notify = getattr(ui, "shell_log_started", None)
        if callable(notify):
            try:
                notify(log_path)
            except Exception:
                pass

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
        return _cap(text, cfg.max_output, cfg, "run_shell") + \
            f"\n日志: {log_path}"

    if hard_s <= yield_s:
        _terminate_shell_process(proc)
        out = _read_log_all(log_path)
        return _cap(f"命令超时({hard_s}s), 已终止\n{out}",
                    max(cfg.max_output, 200), cfg, "run_shell") + \
            f"\n日志: {log_path}"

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

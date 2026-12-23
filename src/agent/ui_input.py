"""交互输入：prompt_toolkit 优先，readline 降级。

从 ui.py 拆出；_ui/_input/_log 等入口仍在 ui.py。
"""
from __future__ import annotations

import atexit
import os
import select
import sys

from .tools import running_shell_count

try:
    import readline as _readline
except ImportError:
    try:
        import pyreadline3 as _readline
    except ImportError:
        _readline = None

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.completion import Completer, Completion
    from prompt_toolkit.formatted_text import ANSI as _PTANSI
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.output import ColorDepth as _PTColorDepth
    from prompt_toolkit.styles import Style
    _HAS_PT = True
except ImportError:
    _HAS_PT = False
    _PTANSI = None
    Completer = object
    Completion = None
    PromptSession = None
    _PTColorDepth = None


# ---------------------------------------------------------------------------
# 输入：prompt_toolkit 优先，readline 降级
# ---------------------------------------------------------------------------

class _AgentCompleter(Completer):
    """Tab 补全：/命令、/cd 与 /load 的路径、普通输入的文件路径。"""

    def __init__(self, root_getter):
        self._root = root_getter

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        stripped = text.lstrip()
        if stripped.startswith("/"):
            word = stripped
            first = word.split(" ", 1)[0]
            if first in ("/cd", "/load") and " " in word:
                yield from self._path_completions(word)
                return
            matches = [cmd for cmd in COMMANDS if cmd.startswith(word)]
            if matches:
                for cmd in matches:
                    yield Completion(cmd, start_position=-len(word))
                return
            # 不是命令前缀时按绝对路径补全（如 /tmp/...）。
        if text and not text.endswith(" "):
            yield from self._path_completions(text)

    def _path_completions(self, word):
        import glob as _glob
        parts = word.split(" ")
        target = parts[-1]
        base = os.path.expanduser(target) if target else ""
        absolute = os.path.isabs(base) or target.startswith("~")
        if not os.path.isabs(base):
            base = os.path.join(self._root(), base)
        prefix = os.path.dirname(base) or "."
        pattern = os.path.basename(base) + "*"
        try:
            names = sorted(_glob.glob(os.path.join(prefix, pattern)))
        except OSError:
            return
        for name in names[:50]:
            is_dir = os.path.isdir(name)
            if absolute:
                suggestion = name
            else:
                suggestion = os.path.relpath(name, self._root())
            if is_dir:
                suggestion += "/"
            yield Completion(suggestion, start_position=-len(parts[-1]))


class _Input:
    """统一输入接口；readline 分支保留原有粘贴探测与续行逻辑。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.pt = None
        self.rl = None
        if _HAS_PT and sys.stdin.isatty():
            try:
                directory = os.path.dirname(HISTORY_FILE)
                if directory:
                    os.makedirs(directory, exist_ok=True)
                completer = _AgentCompleter(lambda: self.cfg.root)
                kb = KeyBindings()

                @kb.add("enter")
                def _submit(event):
                    buf = event.current_buffer
                    if buf.complete_state:
                        completion = buf.complete_state.current_completion
                        if completion is not None:
                            buf.apply_completion(completion)
                        else:
                            buf.cancel_completion()
                        return
                    doc = buf.document
                    if doc.text.endswith("\\") and doc.is_cursor_at_the_end:
                        buf.delete_before_cursor(1)
                        buf.insert_text("\n")
                        return
                    buf.validate_and_handle()

                @kb.add("escape", "enter")
                @kb.add("c-j")
                def _newline(event):
                    event.current_buffer.insert_text("\n")

                ui = getattr(self.cfg, "ui", None)
                ui = getattr(self.cfg, "ui", None)
                use_truecolor = bool(ui is not None and getattr(ui, "truecolor", False))
                toolbar_style = ("bg:#12333d #8fb4bc" if use_truecolor
                                 else "bg:#005f87 #d0d0d0")
                self.pt = PromptSession(
                    history=FileHistory(HISTORY_FILE),
                    auto_suggest=AutoSuggestFromHistory(),
                    completer=completer,
                    complete_while_typing=False,
                    key_bindings=kb,
                    multiline=True,
                    prompt_continuation="  …> ",
                    bottom_toolbar=self._toolbar,
                    color_depth=(_PTColorDepth.DEPTH_24_BIT if use_truecolor
                                 else _PTColorDepth.DEPTH_8_BIT)
                    if _PTColorDepth is not None else None,
                    style=Style.from_dict({
                        "bottom-toolbar": toolbar_style,
                    }),
                )
                return
            except Exception:
                self.pt = None
        if _readline is not None:
            self._setup_readline()

    def _toolbar(self):
        lines = []
        ui = getattr(self.cfg, "ui", None)
        usage = getattr(ui, "usage_text", "") if ui is not None else ""
        if usage:
            lines.append(self._usage_bar_line(usage, ui))
        try:
            jobs = running_shell_count(self.cfg)
        except Exception:
            jobs = 0
        if jobs:
            lines.append(f"⚙ 后台任务 {jobs} 个运行中 · /jobs")
        return "\n".join(lines)

    def _usage_bar_line(self, usage: str, ui):
        """底栏用量行：用量 | 模型 | 目录，随终端宽度从右往左省略。"""
        usage_parts = [p.strip() for p in usage.split("|") if p.strip()]
        if not usage_parts:
            return ""
        model = getattr(self.cfg, "model", "") or ""
        root = getattr(self.cfg, "root", "") or ""
        name = _prompt_label(root) if root else ""
        extras = [x for x in (model, name) if x]
        if ui is None:
            return " | ".join(usage_parts + extras)
        width = ui._term_width()

        def compose():
            return " | ".join(usage_parts + extras)

        while extras and ui._text_width(compose()) > width:
            extras.pop()
        while ui._text_width(compose()) > width:
            idx = next((i for i, p in enumerate(usage_parts)
                        if "t/s" in p or "缓存" in p), None)
            if idx is None or len(usage_parts) <= 1:
                break
            usage_parts.pop(idx)
        return compose()

    def _prompt_message(self):
        # 注意：prompt_toolkit 每帧重绘都会调用这个回调，
        # 不能在这里消费状态或打印，只返回提示符本身。
        ui = getattr(self.cfg, "ui", None)
        if ui is not None:
            text = ui.prompt(self.cfg.root)
        else:
                text = f"{_prompt_label(self.cfg.root)} ❯ "
        if _PTANSI is not None:
            return _PTANSI(text)
        return text

    def _setup_readline(self):
        rl = _readline
        self.rl = rl
        try:
            rl.set_history_length(1000)
            rl.set_auto_history(False)
        except (AttributeError, OSError):
            pass
        try:
            if os.path.exists(HISTORY_FILE):
                rl.read_history_file(HISTORY_FILE)
        except Exception:
            pass
        try:
            atexit.register(self._save_readline_history)
        except Exception:
            pass
        try:
            rl.set_completer(self._rl_completer)
            if "libedit" in (rl.__doc__ or "").lower():
                rl.parse_and_bind("bind ^I rl_complete")
            else:
                rl.parse_and_bind("tab: complete")
        except Exception:
            pass

    def _save_readline_history(self):
        if self.rl is None:
            return
        try:
            directory = os.path.dirname(HISTORY_FILE)
            if directory:
                os.makedirs(directory, exist_ok=True)
            self.rl.write_history_file(HISTORY_FILE)
        except Exception:
            pass

    def _rl_completer(self, text, state):
        if not text.startswith("/"):
            return None
        matches = [c for c in COMMANDS if c.startswith(text)]
        return matches[state] if state < len(matches) else None

    def add_history(self, text: str) -> None:
        if self.rl is None:
            return
        try:
            self.rl.add_history(text)
        except Exception:
            pass

    def prompt(self, root: str):
        return self.prompt_raw(root)

    def prompt_raw(self, root: str):
        """返回输入文本；EOF 返回 None，Ctrl-C 抛出 KeyboardInterrupt。"""
        ui = getattr(self.cfg, "ui", None)
        if self.pt is not None:
            if ui is not None:
                sep = ui.take_prompt_separator()
                if sep:
                    print(sep, end="", flush=True)
            try:
                result = self.pt.prompt(self._prompt_message)
            except EOFError:
                return None
            if result is None:
                return None
            return result.strip()
        prompt_text = (ui.prompt(root) if ui is not None
                       else f"{_prompt_label(root)} ❯ ")
        if ui is not None:
            sep = ui.take_prompt_separator()
            if sep:
                print(sep, end="", flush=True)
        try:
            line = input(prompt_text)
        except EOFError:
            return None
        pasted = _read_pasted_lines()
        if pasted:
            try:
                tail = input("  ...> ")
            except EOFError:
                return None
            parts = [line] + pasted
            if tail:
                parts.append(tail)
            return "\n".join(parts).strip()
        parts = []
        while line.endswith("\\"):
            parts.append(line[:-1])
            try:
                line = input("  ...> ")
            except EOFError:
                return None
        parts.append(line)
        return "\n".join(parts).strip()


def _read_pasted_lines():
    """读完终端里紧跟在第一行后的粘贴内容（仅 TTY）。"""
    if not sys.stdin.isatty():
        return []
    try:
        if not select.select([sys.stdin], [], [], 0.05)[0]:
            return []
    except (OSError, ValueError):
        return []
    lines = []
    buf = getattr(sys.stdin, "buffer", None)
    while True:
        try:
            raw = buf.readline() if buf is not None else sys.stdin.readline()
        except OSError:
            break
        if not raw:
            break
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        lines.append(raw.rstrip("\r\n"))
        try:
            if not select.select([sys.stdin], [], [], 0.05)[0]:
                break
        except (OSError, ValueError):
            break
    return lines


from .ui import COMMANDS, HISTORY_FILE, _prompt_label  # noqa: E402  (末尾导入, 避免循环)

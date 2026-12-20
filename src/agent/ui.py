"""终端界面：颜色、Markdown 渲染、等待动画、工具结果展示与交互输入。

输入优先使用 prompt_toolkit（多行编辑、Ctrl+R 搜索、右侧状态栏、
Tab 补全命令与路径）；不可用时降级为 readline + 手写粘贴探测。
"""
from __future__ import annotations

import atexit
import io
import json
import os
import re
import select
import shutil
import signal
import sys
import tempfile
import threading
import time
import unicodedata
import weakref

from . import markdown as md
from .markdown import _MarkdownStream  # noqa: F401  (llm.py/测试沿用旧导入路径)
from .tools import is_error_result, running_shell_count
from .version import VERSION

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
    from prompt_toolkit.styles import Style
    _HAS_PT = True
except ImportError:
    _HAS_PT = False
    _PTANSI = None
    Completer = object
    Completion = None
    PromptSession = None

try:
    from prompt_toolkit.lexers import PygmentsLexer
    try:
        from pygments.lexers import MarkdownLexer
    except ImportError:
        from pygments.lexers.markdown import MarkdownLexer
except ImportError:
    PygmentsLexer = None
    MarkdownLexer = None

try:
    from rich.console import Console as _RichConsole
    from rich.markdown import Markdown as _RichMarkdown
    from rich.theme import Theme as _RichTheme
    _HAS_RICH = True
except ImportError:
    _RichConsole = None
    _RichMarkdown = None
    _RichTheme = None
    _HAS_RICH = False

HISTORY_FILE = os.path.expanduser(
    os.environ.get("AGENT_HISTORY_FILE", "~/.Agent/history"))

# 命令清单单一来源：补全(COMMANDS)与 /help 文案都从这里派生。
COMMAND_HELP = [
    ("/new", "开始新对话"),
    ("/n", "交接新对话：先把当前会话生成交接报告存盘，再带着报告开新对话"),
    ("/cd", "<目录> 切换根目录（保留对话）"),
    ("/status", "显示当前配置与上下文额度"),
    ("/model", "列出模型 profile；/model <名字> 切换（下一轮生效）"),
    ("/jobs", "查看后台 shell 会话；/jobs kill <id> 终止"),
    ("/me", "查看用户长期信息；/me <内容> 追加长期偏好"),
    ("/lessons", "踩坑经验库；promote|discard <id> 转正/丢弃"),
    ("/skills", "用户技能库；/skills delete <name> 删除"),
    ("/compact", "把较早历史压缩成摘要（保留最近轮次）"),
    ("/save", "把当前会话手动保存到 ~/.Agent/sessions/"),
    ("/resume", "继续最近一次自动保存的会话"),
    ("/load", "列出已保存会话（含自动）；/load <序号或文件名> 加载"),
    ("/help", "显示本帮助（也可以直接输入 ?）"),
    ("/exit", "退出 (/quit 相同)"),
]
COMMANDS = [cmd for cmd, _ in COMMAND_HELP] + ["/quit"]

# 工具输出超过这个行数（或字符数）时，完整内容写入临时文件。
TOOL_OUTPUT_PREVIEW_LINES = 15
TOOL_OUTPUT_FILE_THRESHOLD = 2000

# 自动创建的随机根目录名（agent-YYYYmmdd-HHMMSS-xxxx）不直接显示在提示符里。
_AUTO_ROOT_RE = re.compile(r"^agent-\d{8}-\d{6}-")


def _prompt_label(root: str) -> str:
    name = os.path.basename(root.rstrip(os.sep)) or os.sep
    if _AUTO_ROOT_RE.match(name):
        return "acat"
    return name


class Terminal:
    """终端输出样式；非 TTY 时自动降级为纯文本。"""

    last_saved_path = None  # 最近一次落盘的完整工具输出路径（显示在底栏）

    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    CYAN = "\033[36m"
    # 24-bit 色（COLORTERM=truecolor 时替换基本色）
    TRUE_YELLOW = "\033[38;2;215;186;70m"
    TRUE_CYAN = "\033[38;2;86;182;194m"
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, no_color: bool = False, no_spinner: bool = False):
        self._at_line_start = True  # 光标是否在行首, 不在则先补换行再开新行
        self._pending = None  # brief 模式暂存的工具行, 拿到结果再打
        tty = sys.stdout.isatty()
        self.color = bool(
            not no_color
            and tty
            and os.environ.get("TERM") != "dumb"
            and "NO_COLOR" not in os.environ
        )
        self.truecolor = bool(
            self.color and os.environ.get("COLORTERM", "").lower() == "truecolor")
        self.spinner_on = bool(not no_spinner and tty)
        self.rich = tty
        self._spinner_lock = threading.RLock()
        self._spinner_active = False
        self._current_spinner = None
        self.status_bar = False
        self.usage_text = ""
        self._install_resize_hook()
        self._install_exit_hooks()

    def _install_exit_hooks(self):
        """退出时擦除 spinner / 推理临时区，避免残留字符。"""
        try:
            atexit.register(_cleanup_terminal_ref, weakref.ref(self))
        except Exception:
            pass
        if threading.current_thread() is not threading.main_thread():
            return
        if not (sys.stdout.isatty() or sys.stderr.isatty()):
            return
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                prev = signal.getsignal(sig)
                ref = weakref.ref(self)

                def handler(signum, frame, prev=prev, ref=ref):
                    term = ref()
                    if term is not None:
                        term.cleanup()
                    if callable(prev):
                        prev(signum, frame)
                        return
                    if prev == signal.SIG_IGN:
                        return
                    try:
                        signal.signal(signum, signal.SIG_DFL)
                    except (OSError, ValueError):
                        pass
                    os.kill(os.getpid(), signum)

                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass

    def cleanup(self):
        """尽力清除尚未结束的 spinner 和临时输出区（可重复调用）。"""
        spinner = self._current_spinner
        if spinner is not None:
            try:
                spinner.cancel()
            except Exception:
                pass
        try:
            if self._spinner_active:
                self._spinner_active = False
                if not self._spinner_lock.acquire(timeout=0.2):
                    return
                try:
                    sys.stderr.write("\r\033[2K")
                    sys.stderr.flush()
                finally:
                    self._spinner_lock.release()
        except Exception:
            pass
        finally:
            try:
                if getattr(self, "_reasoning_active", False):
                    self.reasoning_end()
            except Exception:
                pass

    def _install_resize_hook(self):
        """SIGWINCH 时重算临时输出区宽度, 避免窗口变窄后折行错位。"""
        if not hasattr(signal, "SIGWINCH"):
            return
        try:
            prev = signal.getsignal(signal.SIGWINCH)

            def handler(signum, frame):
                if getattr(self, "_reasoning_active", False):
                    columns, _ = self._term_size()
                    self._reasoning_width = max(20, columns - 1)
                if callable(prev) and prev not in (signal.SIG_IGN, signal.SIG_DFL):
                    prev(signum, frame)

            signal.signal(signal.SIGWINCH, handler)
        except (ValueError, OSError):
            pass

    def paint(self, text: str, *codes: str) -> str:
        if self.truecolor:
            codes = tuple(
                self.TRUE_YELLOW if c == self.YELLOW else
                self.TRUE_CYAN if c == self.CYAN else c
                for c in codes)
        if not self.color or not codes:
            return text
        return "".join(codes) + text + self.RESET

    def _inline_markdown(self, text: str, base=()) -> str:
        return md.inline_markdown(self, text, base)

    def _md_line(self, line: str, state: dict) -> str:
        return md.md_line(self, line, state)

    def rich_enabled(self) -> bool:
        return bool(_HAS_RICH and self.rich)

    def markdown(self, text: str) -> str:
        """Markdown 渲染：有 rich 时用 rich（代码高亮/表格），否则手写降级。"""
        if not text:
            return ""
        if self.rich_enabled():
            try:
                return self.rich_markdown(text)
            except Exception:
                pass
        return self.legacy_markdown(text)

    def rich_markdown(self, text: str) -> str:
        return md.rich_markdown(self, text)

    def legacy_markdown(self, text: str) -> str:
        """手写 Markdown 排版（rich 不可用或非 TTY 时的降级路径）。"""
        return md.legacy_markdown(self, text)

    def startup(self, cfg):
        if self.rich_enabled():
            try:
                self._startup_panel(self._config_rows(cfg))
                return
            except Exception:
                pass
        print()
        print(f"{self.paint('acat ' + VERSION, self.BOLD, self.CYAN)}  "
              f"{self.paint('本地编程助手', self.DIM)}")
        for name, value in self._config_rows(cfg):
            style = self.YELLOW if name == "Shell" and cfg.allow_shell else self.DIM
            print(f"  {self.paint(name.ljust(4), self.DIM)}  {self.paint(value, style)}")
        print()
        print(self.paint("输入任务开始对话；/help 查看命令，/exit 退出。", self.DIM))
        print()

    def _startup_panel(self, rows):
        from rich.console import Console as _Console
        from rich.panel import Panel as _Panel
        from rich.text import Text as _Text
        body = _Text()
        for i, (name, value) in enumerate(rows):
            body.append(f"{name.ljust(4)}  ", style="dim")
            body.append(value + ("\n" if i < len(rows) - 1 else ""))
        buf = io.StringIO()
        _Console(file=buf, width=max(20, self._term_size()[0]),
                legacy_windows=False,
                color_system="truecolor" if self.truecolor else "standard",
                force_terminal=self.color, no_color=not self.color).print(
            _Panel(body, title=f"[bold]acat {VERSION}[/bold] · 本地编程助手",
                   border_style="cyan", expand=False, padding=(0, 2)), end="")
        print(buf.getvalue().rstrip("\n"))
        print()
        print(self.paint("输入任务开始对话；/help 查看命令，/exit 退出。", self.DIM))
        print()

    def prompt(self, root):
        name = _prompt_label(root)
        return f"{self.paint(name, self.BOLD)} {self.paint('❯', self.CYAN)} "

    def cont_prompt(self):
        return "  …> "

    def help(self):
        print()
        print(self.paint("可用命令", self.BOLD))
        width = max(len(cmd) for cmd, _ in COMMAND_HELP)
        for cmd, desc in COMMAND_HELP:
            print(f"  {cmd.ljust(width)} {desc}")
            if cmd == "/cd":
                print(self.paint("  " + " " * width + " 直接输入绝对目录路径也会切换根目录。",
                                 self.DIM))
        print(self.paint("  支持多行粘贴（粘贴后按 Enter 提交）与行尾 \\ 续写；"
                         "Tab 补全命令/路径；Ctrl+R 搜索历史；"
                         "Alt+Enter 或 Ctrl+J 换行。", self.DIM))
        print(self.paint("  Ctrl+C：一次取消当前输入/当前轮，短时间内连按两次退出。",
                         self.DIM))
        print()

    def _config_rows(self, cfg):
        rows = [
            ("根目录", str(cfg.root)),
            ("临时目录", str(cfg.temp_root)),
            ("模型", cfg.model),
            ("接口", cfg.url),
            ("Shell", "开启" if cfg.allow_shell else "关闭"),
            ("联网技能", "开启" if getattr(cfg, "web", True) else "关闭"),
        ]
        if getattr(cfg, "auto_tools", False):
            active = sorted(getattr(cfg, "_active_skills", set()) or set())
            rows.append(("工具", "按需 · 当前: " + (", ".join(active) or "基础")))
        else:
            rows.append(("工具", "全部暴露"))
        context7_state = "关闭"
        if getattr(cfg, "web", True):
            context7_state = ("已配置 key" if getattr(cfg, "context7_api_key", "")
                              else "匿名（低限额）")
        rows.append(("文档搜索", f"Context7 · {context7_state}"))
        if getattr(cfg, "web", True):
            search_parts = []
            if getattr(cfg, "searxng_url", ""):
                search_parts.append("SearXNG")
            search_parts.append(
                "AnySearch(已配置 key)" if getattr(cfg, "anysearch_api_key", "")
                else "AnySearch(匿名)")
            if getattr(cfg, "tavily_api_key", ""):
                search_parts.append("Tavily")
            if getattr(cfg, "firecrawl_api_key", ""):
                search_parts.append("Firecrawl")
            rows.append(("网页搜索", " + ".join(search_parts)))
        else:
            rows.append(("网页搜索", "关闭"))
        vision_state = "关闭"
        if getattr(cfg, "vision", True):
            if getattr(cfg, "native_vision", False):
                vision_state = "主模型直接看图"
            else:
                vision_state = ("已配置" if getattr(cfg, "vision_api_key", "")
                                else "缺少 API key")
        rows.append(("看图模型", f"{getattr(cfg, 'vision_model', '(未配置)')} · {vision_state}"))
        rows.append(("推理强度", cfg.reasoning or "(不发送)"))
        context = getattr(cfg, "context", 0) or 0
        rows.append(("上下文", f"{context:,} tokens" if context else "未知（只显示用量）"))
        rows.append(("输出", f"max_tokens={cfg.max_tokens} · 上限 {cfg.max_tokens_cap}"
                    f" · 自动重试 {'开' if cfg.auto_retry else '关'}"))
        rows.append(("压缩", f"自动 {'开' if cfg.auto_compact else '关'}"
                    f" · 阈值 {int(cfg.compact_ratio * 100)}% · 保留 {cfg.keep_turns} 轮"))
        rows.append(("流式", f"{'开启' if getattr(cfg, 'stream', True) else '关闭'}"
                    f" · 推理显示 {'临时显示' if getattr(cfg, 'show_reasoning', False) else '隐藏'}"))
        rows.append(("最大步数", f"{cfg.max_steps} · 重试 {cfg.retries} 次 · 超时 {cfg.timeout}s"))
        return rows

    def status(self, cfg):
        rows = self._config_rows(cfg)
        if self.rich_enabled():
            try:
                self._status_table(rows)
                return
            except Exception:
                pass
        print()
        print(self.paint("当前配置", self.BOLD))
        width = max(len(k) for k, _ in rows)
        for k, v in rows:
            print(f"  {self.paint(k.ljust(width), self.DIM)}  {v}")
        print()

    def _status_table(self, rows):
        from rich.console import Console as _Console
        from rich.table import Table as _Table
        table = _Table(show_header=False, box=None, padding=(0, 2),
                       title="[bold]当前配置[/bold]", title_justify="left")
        table.add_column(style="dim", no_wrap=True)
        table.add_column()
        for k, v in rows:
            table.add_row(k, v)
        buf = io.StringIO()
        _Console(file=buf, width=max(20, self._term_size()[0]),
                 legacy_windows=False,
                 color_system="truecolor" if self.truecolor else "standard",
                 force_terminal=self.color, no_color=not self.color).print(
            table, end="")
        print()
        print(buf.getvalue().rstrip("\n"))
        print()

    # 工具图标：按工具名前缀匹配
    TOOL_ICONS = (
        ("web", "🌐"), ("search", "🔍"), ("read", "📖"), ("get", "📖"),
        ("list", "📖"), ("glob", "📖"), ("grep", "📖"), ("find", "📖"),
        ("write", "📝"), ("edit", "📝"), ("create", "📝"), ("patch", "📝"),
        ("shell", "⚙️"), ("bash", "⚙️"), ("exec", "⚙️"), ("run", "⚙️"),
        ("python", "🐍"),
    )

    @classmethod
    def tool_icon(cls, name: str) -> str:
        low = (name or "").lower()
        for prefix, icon in cls.TOOL_ICONS:
            if prefix in low:
                return icon
        return "🛠️"

    def tool_call(self, step, name, args, brief=False):
        step_text = self.paint(f"[{step}]", self.DIM)
        arrow = self.paint("→", self.DIM)
        name_text = self.paint(name, self.BOLD, self.CYAN)
        args_text = ""
        if brief:
            # 安静模式: 只附关键参数(路径/查询/命令), 一行不刷屏
            args_text = self._brief_args(args)
        else:
            try:
                args_text = json.dumps(args, ensure_ascii=False)
            except (TypeError, ValueError):
                args_text = str(args)
            if len(args_text) > 80:
                args_text = args_text[:77] + "..."
        if brief:
            # 安静模式: 调用行先攒着, 拿到结果再一次性打"整行+✓/✗",
            # 避免 spinner 用 \r 重绘把未完结的行盖掉
            self._pending = (step_text, self.tool_icon(name), arrow, name_text,
                             self.paint(args_text, self.DIM))
            return
        lead = "" if self._at_line_start else "\n"
        print(f"{lead}{step_text} {self.tool_icon(name)} {arrow} {name_text} "
              f"{self.paint(args_text, self.DIM)}".rstrip(), end="\n", flush=True)
        self._at_line_start = False

    @staticmethod
    def _brief_args(args) -> str:
        """挑出最能定位这次调用的一个参数值, 压平换行后截到 200 字符。"""
        if not isinstance(args, dict):
            return ""
        for key in ("pattern", "query", "cmd", "path", "url", "name",
                    "old_string", "content"):
            v = args.get(key)
            if isinstance(v, str) and v:
                line = " ".join(v.split())  # 多行命令压成一行, 否则 python -c " 只剩半截
                return line[:200] + ("..." if len(line) > 200 else "")
        return ""

    def tool_result(self, result, temp_root=None, brief=False, name=None):
        text = result or ""
        is_err = is_error_result(text)
        mark = self.paint("✗" if is_err else "✓",
                          self.RED if is_err else self.GREEN)
        if brief and name == "shell_session" and not is_err:
            # shell_session 成功时也显示返回内容, 方便看后台任务状态
            lines = text.splitlines() or ["(无输出)"]
            for i, line in enumerate(lines[:TOOL_OUTPUT_PREVIEW_LINES]):
                if len(line) > 160:
                    line = line[:157] + "..."
                prefix = "    ← " if i == 0 else "      "
                print(self.paint(prefix + line, self.DIM), flush=True)
            self._at_line_start = True
            return
        if brief:
            # 安静模式: 成功不占行(由 tool_call 行尾补 ✓); 失败才另起一行带首行错误
            pending = getattr(self, "_pending", None)
            self._pending = None
            if pending:
                lead = "" if self._at_line_start else "\n"
                step_text, icon, arrow, name_text, args_text = pending
                if not is_err:
                    print(f"{lead}{step_text} {icon} {arrow} {name_text} {args_text} "
                          f"{self.paint('✓', self.GREEN)}\n".rstrip() + "",
                          end="\n", flush=True)
                    self._at_line_start = True
                    return
                print(f"{lead}{step_text} {icon} {arrow} {name_text} {args_text}\n"
                      f"    ← ✗ {self.paint(text.splitlines()[0][:160], self.RED)}\n",
                      end="", flush=True)
                self._at_line_start = True
                return
            if is_err:
                lead = "" if self._at_line_start else "\n"
                print(f"{lead}    ← ✗ {self.paint(text.splitlines()[0][:160], self.RED)}\n",
                      flush=True)
                self._at_line_start = True
            else:
                lead = "" if self._at_line_start else " "
                print(f"{lead}{self.paint('✓', self.GREEN)}", flush=True)
                self._at_line_start = False
            return
        lines = text.splitlines() or ["(无输出)"]
        style = (self.RED,) if is_err else (self.DIM,)
        for i, line in enumerate(lines[:TOOL_OUTPUT_PREVIEW_LINES]):
            if len(line) > 160:
                line = line[:157] + "..."
            prefix = f"    ← {mark} " if i == 0 else "      "
            print(self.paint(prefix + line, *style), flush=True)
        if (len(lines) > TOOL_OUTPUT_PREVIEW_LINES
                or len(text) > TOOL_OUTPUT_FILE_THRESHOLD):
            path = self._save_tool_output(text, temp_root)
            if path:
                Terminal.last_saved_path = path
            elif len(lines) > TOOL_OUTPUT_PREVIEW_LINES:
                print(self.paint(
                    f"      … 其余 {len(lines) - TOOL_OUTPUT_PREVIEW_LINES} 行已省略",
                    self.DIM), flush=True)

    @staticmethod
    def _save_tool_output(text: str, temp_root=None):
        """把长工具输出写入临时目录，返回完整路径；失败返回 None。"""
        base = (temp_root or os.environ.get("AGENT_TEMP_ROOT")
                or tempfile.gettempdir())
        base = os.path.realpath(os.path.expanduser(base))
        try:
            os.makedirs(base, exist_ok=True)
            fd, path = tempfile.mkstemp(prefix="agent-tool-", suffix=".txt",
                                        dir=base)
            with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
                f.write(text)
                if text and not text.endswith("\n"):
                    f.write("\n")
            return path
        except (OSError, ValueError):
            return None

    def search_details(self, items):
        """终端显示搜索到的标题和日期，不显示 URL/摘要。"""
        items = [item for item in (items or []) if isinstance(item, dict)]
        if not items:
            return
        print(self.paint("  搜索结果（标题 / 日期）", self.DIM))
        for index, item in enumerate(items, 1):
            title = " ".join(str(item.get("title") or "(无标题)").split())
            if len(title) > 120:
                title = title[:117] + "..."
            date = str(
                item.get("published_at") or item.get("published")
                or item.get("publishedDate") or "")
            date = date or "日期未提供"
            print(f"    R{index}. {title} — {self.paint(date, self.DIM)}")

    def note(self, step, text):
        """工具调用间隙的进展播报(模型随工具调用一起返回的正文), 弱化显示。"""
        text = " ".join((text or "").split())
        if not text:
            return
        if len(text) > 120:
            text = text[:117] + "..."
        lead = "" if self._at_line_start else "\n"
        step_text = self.paint(f"[{step}]", self.DIM)
        print(f"{lead}{step_text} 💬 {self.paint(text, self.DIM)}",
              end="\n", flush=True)
        self._at_line_start = False

    def answer(self, step, content, show_header=True, elapsed=None):
        print()
        if show_header:
            header = f"✻ 完成 [{step}]"
            if elapsed:
                header += f" · {elapsed:.1f}s"
            print(self.paint(header, self.BOLD, self.GREEN))
        body = content or "(空响应)"
        print(self.markdown(body) if self.rich else body)

    def references(self, sources, missing=None):
        """显示页面级引用来源；sources 由工具返回的元数据生成。"""
        missing = missing or []
        if not sources and not missing:
            return
        print()
        if sources:
            print(self.paint("参考来源", self.BOLD))
            for source in sources:
                title = str(source.get("title") or source.get("url") or "")
                url = str(source.get("url") or "")
                sid = source.get("id") or ""
                print(f"[{sid}] {title}")
                if url and url != title:
                    print(self.paint(f"    {url}", self.DIM))
                published = source.get("published")
                if published:
                    print(self.paint(f"    发布时间: {published}", self.DIM))
        if missing:
            print(self.paint(
                "警告: 引用了不存在的来源: " + ", ".join(missing), self.YELLOW))

    def usage(self, text):
        # token 只在最底部全局状态栏常驻最近一次用量；没有状态栏时才打印
        if self.status_bar:
            self.usage_text = text
            return
        print(self.paint(text, self.DIM), file=sys.stderr, flush=True)

    def _term_size(self):
        try:
            size = os.get_terminal_size(sys.stderr.fileno())
            return size.columns, size.lines
        except (OSError, ValueError, AttributeError):
            size = shutil.get_terminal_size((80, 24))
            return size.columns, size.lines

    @staticmethod
    def _char_width(ch: str) -> int:
        if ch == "\t":
            return 4
        if unicodedata.combining(ch):
            return 0
        if ord(ch) < 32 or ord(ch) == 127:
            return 0
        return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1

    def reasoning_capable(self) -> bool:
        return bool(self.rich and sys.stderr.isatty()
                    and os.environ.get("TERM") != "dumb")

    def reasoning_begin(self) -> bool:
        """在当前屏幕显示推理内容；结束时清除这几行。"""
        if not self.reasoning_capable():
            return False
        columns, _ = self._term_size()
        self._reasoning_width = max(20, columns - 1)
        self._reasoning_lines = 1
        self._reasoning_col = 0
        self._reasoning_active = True
        sys.stderr.write(self.paint("推理中", self.DIM) + "\n")
        sys.stderr.flush()
        return True

    def reasoning_write(self, text: str) -> None:
        if not text or not getattr(self, "_reasoning_active", False):
            return
        out = []
        for ch in text:
            if ch == "\r":
                continue
            if ch == "\n":
                out.append("\n")
                self._reasoning_lines += 1
                self._reasoning_col = 0
                continue
            if unicodedata.combining(ch):
                out.append(ch)
                continue
            if ch == "\t":
                spaces = 4 - (self._reasoning_col % 4)
                for _ in range(spaces):
                    if self._reasoning_col + 1 > self._reasoning_width:
                        out.append("\n")
                        self._reasoning_lines += 1
                        self._reasoning_col = 0
                    out.append(" ")
                    self._reasoning_col += 1
                continue
            width = self._char_width(ch)
            if width == 0:
                continue
            if self._reasoning_col + width > self._reasoning_width:
                out.append("\n")
                self._reasoning_lines += 1
                self._reasoning_col = 0
            out.append(ch)
            self._reasoning_col += width
        if out:
            sys.stderr.write(self.paint("".join(out), self.DIM))
            sys.stderr.flush()

    def reasoning_end(self) -> None:
        if not getattr(self, "_reasoning_active", False):
            return
        if self._reasoning_col > 0:
            sys.stderr.write("\n")
            self._reasoning_lines += 1
            self._reasoning_col = 0
        lines = self._reasoning_lines
        rows = self._term_size()[1]
        if lines >= rows:
            sys.stderr.write("\033[2J\033[H")
        elif lines > 0:
            sys.stderr.write(f"\033[{lines}A\033[J")
        sys.stderr.flush()
        self._reasoning_active = False
        self._reasoning_lines = 0
        self._reasoning_col = 0

    def transient_begin(self, header: str = "输出") -> bool:
        """临时显示区（如 shell 实时输出）；结束时可整体擦除。"""
        if not self.reasoning_capable():
            return False
        columns, _ = self._term_size()
        self._reasoning_width = max(20, columns - 1)
        self._reasoning_lines = 1
        self._reasoning_col = 0
        self._reasoning_active = True
        sys.stderr.write(self.paint(header, self.DIM) + "\n")
        sys.stderr.flush()
        return True

    def transient_write(self, text: str) -> None:
        self.reasoning_write(text)

    def transient_end(self) -> None:
        self.reasoning_end()

    def warn(self, text):
        print(self.paint(text, self.YELLOW), flush=True)

    def error(self, text):
        print(self.paint(text, self.RED), file=sys.stderr, flush=True)

    def log(self, text):
        with self._spinner_lock:
            if self._spinner_active:
                sys.stderr.write("\r\033[2K")
            sys.stderr.write(self.paint(text, self.DIM) + "\n")
            sys.stderr.flush()

    def thinking(self, label="等待模型响应"):
        return _Spinner(self, label)


class _Spinner:
    def __init__(self, term: Terminal, label: str):
        self.term = term
        self.label = label
        self._stop = None
        self._thread = None

    def __enter__(self):
        if not self.term.spinner_on:
            return self
        self._stop = threading.Event()
        self.term._spinner_active = True
        self.term._current_spinner = self
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def cancel(self):
        if self._stop is not None:
            self._stop.set()

    def _run(self):
        i = 0
        started = time.monotonic()
        while not self._stop.wait(0.1):
            frame = self.term.FRAMES[i % len(self.term.FRAMES)]
            label = self.label
            elapsed = int(time.monotonic() - started)
            if elapsed >= 3:
                label = f"{label} · {elapsed}s"
            text = (self.term.paint(frame, self.term.CYAN) + " "
                    + self.term.paint(label, self.term.DIM))
            with self.term._spinner_lock:
                if self.term._spinner_active:
                    sys.stderr.write("\r\033[2K" + text)
                    sys.stderr.flush()
            i += 1

    def __exit__(self, *exc):
        if not self.term.spinner_on or self._thread is None:
            return False
        self._stop.set()
        self._thread.join(timeout=1)
        with self.term._spinner_lock:
            self.term._spinner_active = False
            if self.term._current_spinner is self:
                self.term._current_spinner = None
            sys.stderr.write("\r\033[2K")
            sys.stderr.flush()
        return False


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

                lexer = None
                if PygmentsLexer is not None and MarkdownLexer is not None:
                    lexer = PygmentsLexer(MarkdownLexer)
                self.pt = PromptSession(
                    history=FileHistory(HISTORY_FILE),
                    auto_suggest=AutoSuggestFromHistory(),
                    completer=completer,
                    complete_while_typing=False,
                    lexer=lexer,
                    key_bindings=kb,
                    multiline=True,
                    prompt_continuation="  …> ",
                    bottom_toolbar=self._toolbar,
                    style=Style.from_dict({
                        "bottom-toolbar": "bg:#e8e8e8 #666666",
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
            lines.append(usage)
        try:
            jobs = running_shell_count(self.cfg)
        except Exception:
            jobs = 0
        if jobs:
            lines.append(f"⚙ 后台任务 {jobs} 个运行中 · /jobs")
        return "\n".join(lines)

    def _prompt_message(self):
        ui = getattr(self.cfg, "ui", None)
        label = (ui.prompt(self.cfg.root) if ui is not None
                 else f"{_prompt_label(self.cfg.root)} ❯ ")
        if _PTANSI is not None:
            return _PTANSI(label)
        return label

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
        if self.pt is not None:
            try:
                result = self.pt.prompt(self._prompt_message)
            except EOFError:
                return None
            if result is None:
                return None
            return result.strip()
        ui = getattr(self.cfg, "ui", None)
        prompt_text = (ui.prompt(root) if ui is not None
                       else f"{_prompt_label(root)} ❯ ")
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


def _cleanup_terminal_ref(ref):
    term = ref()
    if term is not None:
        try:
            term.cleanup()
        except Exception:
            pass


def _ui(cfg) -> Terminal:
    ui = getattr(cfg, "ui", None)
    if ui is None:
        ui = Terminal()
        cfg.ui = ui
    return ui


def _input(cfg) -> _Input:
    inp = getattr(cfg, "input", None)
    if inp is None:
        inp = _Input(cfg)
        cfg.input = inp
    return inp


def _log(cfg, text: str) -> None:
    _ui(cfg).log(text)

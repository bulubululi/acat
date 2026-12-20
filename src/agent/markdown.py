"""Markdown 渲染：rich 主路径 + 手写降级 + 流式增量渲染。

函数均接收 Terminal 实例（term），颜色/宽度等能力都取自 term。
"""
from __future__ import annotations

import io
import re
import shutil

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


def _register_plain_style() -> None:
    """注册一个无语法高亮的 pygments 主题（浅灰底 + 统一深灰字），
    供 rich 代码块使用。"""
    try:
        from pygments.style import Style
        from pygments.token import Token
        import pygments.styles as _pyg_styles
    except ImportError:
        return

    class PlainStyle(Style):
        background_color = "#f0f0f0"
        default_style = "#333333"
        styles = {Token: "#333333"}

    globals()["PlainStyle"] = PlainStyle
    _pyg_styles._STYLE_NAME_TO_MODULE_MAP["acat-plain"] = (
        __name__, "PlainStyle")


_register_plain_style()


def inline_markdown(term, text: str, base=()) -> str:
    pieces = []
    for token in re.split(r"(`[^`\n]+`)", text):
        if not token:
            continue
        if len(token) >= 2 and token.startswith("`") and token.endswith("`"):
            code = token[1:-1]
            pieces.append(term.paint(code, *base, term.YELLOW) if term.color
                          else code)
            continue
        for part in re.split(r"(\*\*.+?\*\*)", token):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**") and len(part) >= 4:
                content = part[2:-2]
                pieces.append(term.paint(content, *base, term.BOLD))
            else:
                pieces.append(term.paint(part, *base))
    return "".join(pieces)


def md_line(term, line: str, state: dict) -> str:
    fence = re.match(r"^\s*(`{3,}|~{3,})\s*(.*)$", line)
    if fence:
        if not state.get("in_code"):
            info = fence.group(2).strip()[:30] or "code"
            state["in_code"] = True
            return term.paint("  ┌─ ", term.DIM) + term.paint(info, term.CYAN)
        state["in_code"] = False
        return term.paint("  └─", term.DIM)
    if state.get("in_code"):
        return term.paint("  │ ", term.DIM) + line
    if re.match(r"^\s*([-*_])(?:\s*\1){2,}\s*$", line):
        width = min(shutil.get_terminal_size((80, 24)).columns, 80)
        return term.paint("─" * max(20, width), term.DIM)
    m = re.match(r"^\s{0,3}(#{1,6})\s+(.*)$", line)
    if m:
        level = len(m.group(1))
        glyph = {1: "█", 2: "▌", 3: "▸"}.get(level, "·")
        content = inline_markdown(term, m.group(2).strip(),
                                  (term.BOLD, term.CYAN))
        return term.paint(glyph + " ", term.DIM) + content
    m = re.match(r"^\s{0,3}>\s?(.*)$", line)
    if m:
        return term.paint("│ ", term.DIM) + inline_markdown(term, m.group(1))
    m = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
    if m:
        return (m.group(1) + term.paint("• ", term.CYAN)
                + inline_markdown(term, m.group(2)))
    m = re.match(r"^(\s*)(\d+[.)])\s+(.*)$", line)
    if m:
        return (m.group(1) + term.paint(m.group(2) + " ", term.CYAN)
                + inline_markdown(term, m.group(3)))
    return inline_markdown(term, line)


def rich_markdown(term, text: str) -> str:
    columns, _ = term._term_size()
    buf = io.StringIO()
    kwargs = {"file": buf, "width": max(20, columns),
              "legacy_windows": False,
              "no_color": not term.color}
    if term.color:
        kwargs["force_terminal"] = True
        kwargs["color_system"] = "truecolor" if term.truecolor else "standard"
        # 全部渲染文字只加粗、不染色（沿用终端默认前景）；
        # 代码块保持浅灰底深灰字。
        kwargs["theme"] = _RichTheme({
            "markdown.code": "#333333 on #e6e6e6",
            "markdown.code_block": "#333333 on #f0f0f0",
            "markdown.h1": "bold",
            "markdown.h2": "bold",
            "markdown.h3": "bold",
            "markdown.h4": "bold",
            "markdown.h5": "bold",
            "markdown.h6": "bold",
            "markdown.item.bullet": "bold",
            "markdown.item.number": "bold",
            "markdown.link": "bold underline",
            "markdown.link_url": "bold underline",
            "markdown.block_quote": "bold",
            "markdown.hr": "",
            "markdown.table.border": "bold",
            "markdown.table.header": "bold",
            "markdown.kbd": "bold",
            "markdown.em": "italic",
            "markdown.strong": "bold",
        })
    else:
        kwargs["force_terminal"] = False
    console = _RichConsole(**kwargs)
    console.print(_RichMarkdown(text, code_theme="acat-plain"), end="")
    return buf.getvalue().rstrip("\n")


def legacy_markdown(term, text: str) -> str:
    """手写 Markdown 排版（rich 不可用或非 TTY 时的降级路径）。"""
    if not text:
        return ""
    state = {"in_code": False}
    out = [md_line(term, raw.rstrip("\r\n"), state)
           for raw in text.splitlines()]
    if state.get("in_code"):
        out.append(term.paint("  └─", term.DIM))
    return "\n".join(out)


class _MarkdownStream:
    """按行/按块增量渲染 Markdown, 用于流式输出。

    有 rich 时按空行分隔的块渲染（代码块内的空行不切分），
    这样代码高亮、表格也能在流式输出中生效。
    """

    def __init__(self, term):
        self.term = term
        self.use_rich = term.rich_enabled()
        self.state = {"in_code": False}
        self.buf = ""
        self.block = []
        self.fence = None

    def feed(self, text: str) -> str:
        if self.use_rich:
            return self._feed_rich(text)
        self.buf += text
        out = []
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            out.append(md_line(self.term, line.rstrip("\r"), self.state) + "\n")
        return "".join(out)

    def _render_block(self, lines) -> str:
        block = "\n".join(lines).strip("\n")
        if not block.strip():
            return ""
        try:
            rendered = rich_markdown(self.term, block)
        except Exception:
            rendered = legacy_markdown(self.term, block)
        if not rendered:
            return ""
        return rendered if rendered.endswith("\n") else rendered + "\n"

    def _feed_rich(self, text: str) -> str:
        self.buf += text
        out = []
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            line = line.rstrip("\r")
            fence = re.match(r"^\s*(`{3,}|~{3,})", line)
            if fence:
                marker = fence.group(1)
                char, length = marker[0], len(marker)
                if self.fence is None:
                    self.fence = (char, length)
                elif self.fence[0] == char and length >= self.fence[1]:
                    self.fence = None
            self.block.append(line)
            if self.fence is None and not line.strip():
                out.append(self._render_block(self.block))
                self.block = []
        return "".join(out)

    def finish(self) -> str:
        if self.use_rich:
            if self.buf:
                self.block.append(self.buf.rstrip("\r"))
                self.buf = ""
            out = self._render_block(self.block)
            self.block = []
            self.fence = None
            return out
        out = []
        if self.buf:
            out.append(md_line(self.term, self.buf.rstrip("\r"), self.state) + "\n")
            self.buf = ""
        if self.state.get("in_code"):
            out.append(self.term.paint("  └─", self.term.DIM) + "\n")
            self.state["in_code"] = False
        return "".join(out)

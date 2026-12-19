"""本地编程助手包。

CLI 入口见 :func:`agent.cli.main`；模块划分：
- ``cli``   参数解析、交互循环与任务调度
- ``llm``   HTTP/SSE 请求、上下文估算与压缩
- ``tools`` 工具定义与实现
- ``ui``    终端界面与输出
"""
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 仅供类型检查; 运行时惰性导入, import agent 不再拉起 cli 链
    from .cli import VERSION, main, parse_args, run_chat, run_turn
    from .llm import chat
    from .tools import TOOLS, execute, safe_path, tool_specs
    from .ui import Terminal


def __getattr__(name):
    if name == "__version__":
        from .cli import VERSION
        return VERSION
    if name in ("VERSION", "main", "parse_args", "run_chat", "run_turn"):
        from . import cli
        return getattr(cli, name)
    if name == "chat":
        from .llm import chat
        return chat
    if name in ("TOOLS", "execute", "safe_path", "tool_specs"):
        from . import tools
        return getattr(tools, name)
    if name == "Terminal":
        from .ui import Terminal
        return Terminal
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "TOOLS",
    "VERSION",
    "Terminal",
    "chat",
    "execute",
    "main",
    "parse_args",
    "run_chat",
    "run_turn",
    "safe_path",
    "tool_specs",
]
